"""Persistent ownership, clock and interrupted publication regressions."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from src.routine_sampling import RoutineSampler, export_csv
from test_routine_sampling import pose


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.wall = 1806440400.
        self.mono = 100.
        self.config = {'db_path': str(self.root/'raw.sqlite'), 'target_face_label': 'known:test',
                       'zones': {'living_room': [0,0,1,1]}, 'validated_states': ['standing','sitting']}

    def sampler(self, boot=None, **changes):
        kwargs = {} if boot is None else {'boot_id': boot}
        return RoutineSampler({**self.config, **changes}, wall_clock=lambda:self.wall,
                              monotonic=lambda:self.mono, **kwargs)

    def record(self, sampler):
        sampler.observe([{'face_label':sampler.target,'box':[60,20,260,350],'kpts':pose('sitting')}],
                        (480,640,3),monotonic_at=self.mono)
        return sampler.record_once()

    def saved(self):
        with closing(sqlite3.connect(self.root/'raw.sqlite')) as connection:
            return connection.execute('SELECT timestamp,quality FROM samples ORDER BY timestamp').fetchall()

    def test_concurrent_first_claims_cannot_both_own_database(self):
        start = threading.Barrier(2)
        read_empty = threading.Barrier(2)
        real_connect = sqlite3.connect

        class SnapshotCursor:
            def __init__(self, rows):self.rows=rows
            def fetchone(self):return self.rows[0] if self.rows else None
            def fetchall(self):return self.rows

        class CoordinatedConnection(sqlite3.Connection):
            def execute(self, sql, *args, **kwargs):
                cursor = super().execute(sql,*args,**kwargs)
                # Reproduce the old unlocked read race. A correct writer transaction
                # serializes before this read and must not enter the barrier.
                if sql == 'SELECT signature FROM metadata' and not self.in_transaction:
                    rows=cursor.fetchall()
                    if not rows:read_empty.wait(timeout=3)
                    return SnapshotCursor(rows)
                return cursor

        def connect(*args,**kwargs):
            return real_connect(*args,**{**kwargs,'factory':CoordinatedConnection})

        def writer(target):
            sampler=self.sampler(target_face_label=target)
            start.wait(timeout=3)
            try:return self.record(sampler)
            except ValueError:return False

        with patch('src.routine_sampling.sqlite3.connect',side_effect=connect):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results=list(pool.map(writer,('known:a','known:b')))
        with closing(real_connect(self.root/'raw.sqlite')) as connection:
            signatures=connection.execute('SELECT signature FROM metadata').fetchall()
        self.assertEqual(len(signatures),1)
        self.assertEqual(sum(results),1)

    def test_ambiguous_existing_ownership_rejected_by_writer_and_exporter(self):
        first,second=self.sampler(),self.sampler(target_face_label='known:other')
        with closing(sqlite3.connect(self.root/'raw.sqlite')) as connection:
            connection.execute('CREATE TABLE metadata(signature TEXT NOT NULL)')
            connection.executemany('INSERT INTO metadata VALUES (?)',[(first.signature,),(second.signature,)])
            connection.commit()
        with self.assertRaisesRegex(ValueError,'ownership'):
            self.record(first)
        with self.assertRaisesRegex(ValueError,'ownership'):
            export_csv(self.root/'raw.sqlite',self.root/'out.csv')
        self.assertFalse((self.root/'out.csv').exists())

    def test_same_boot_restart_keeps_clock_quarantine_and_history(self):
        self.record(self.sampler())
        output=self.root/'out.csv'
        export_csv(self.root/'raw.sqlite',output)
        before=output.read_bytes()
        self.wall+=8*86400;self.mono+=10
        restarted=self.sampler()
        self.record(restarted)
        self.assertEqual(restarted.snapshot()['last_quality'],'clock_jump')
        self.assertEqual(sum(q=='ok' for t,q in self.saved()),1)

        with self.assertRaisesRegex(ValueError,'clock'):
            export_csv(self.root/'raw.sqlite',output)
        self.assertEqual(output.read_bytes(),before)
        self.wall+=10;self.mono+=10
        again=self.sampler();self.record(again)
        self.assertEqual(again.snapshot()['last_quality'],'clock_jump')
        self.assertEqual(sum(q=='ok' for t,q in self.saved()),1)

    def test_missing_ownership_cannot_reassign_existing_history(self):
        self.record(self.sampler())
        with closing(sqlite3.connect(self.root/'raw.sqlite')) as connection:
            connection.execute('DROP TABLE metadata');connection.commit()
        with self.assertRaisesRegex(ValueError,'ownership'):
            self.record(self.sampler(target_face_label='known:other'))

    def test_cross_boot_large_jump_does_not_reset_clock_trust(self):
        self.record(self.sampler('boot-a'))
        self.wall+=8*86400;self.mono=5.
        restarted=self.sampler('boot-b');self.record(restarted)
        self.assertEqual(restarted.snapshot()['last_quality'],'clock_jump')
        self.assertEqual(sum(q=='ok' for t,q in self.saved()),1)

    def test_normal_short_reboot_recovers_without_erasing_history(self):
        self.record(self.sampler('boot-a'))
        self.wall+=20;self.mono=5.
        restarted=self.sampler('boot-b');self.record(restarted)
        self.assertEqual(restarted.snapshot()['last_quality'],'ok')
        self.assertEqual(sum(q=='ok' for t,q in self.saved()),2)

    def test_verified_clock_reset_is_one_use_and_survives_restart(self):
        self.record(self.sampler('boot-a'))
        self.wall+=8*86400;self.mono+=10
        self.record(self.sampler('boot-a'))
        self.wall=1806440420.;self.mono=5.
        verified=self.sampler('boot-b',clock_reset_token='verified-once')
        self.record(verified)
        self.assertEqual(verified.snapshot()['last_quality'],'ok')
        self.wall+=8*86400;self.mono+=10
        reused=self.sampler('boot-b',clock_reset_token='verified-once')
        self.record(reused)
        self.assertEqual(reused.snapshot()['last_quality'],'clock_jump')
        self.assertEqual(sum(q=='ok' for t,q in self.saved()),2)

    def test_legacy_clockless_database_waits_for_verified_time(self):
        self.record(self.sampler())
        with closing(sqlite3.connect(self.root/'raw.sqlite')) as connection:
            connection.execute('DROP TABLE IF EXISTS clock_state');connection.commit()
        self.wall+=8*86400;self.mono+=10
        migrated=self.sampler();self.record(migrated)
        self.assertEqual(migrated.snapshot()['last_quality'],'clock_jump')
        self.assertEqual(sum(q=='ok' for t,q in self.saved()),1)

    def test_any_previous_verification_token_cannot_be_replayed_after_another(self):
        self.record(self.sampler())
        for token in ('verification-a','verification-b'):
            self.wall+=10;self.mono+=10
            self.record(self.sampler(clock_reset_token=token))
        output=self.root/'out.csv';export_csv(self.root/'raw.sqlite',output)
        previous=output.read_bytes()
        self.wall+=8*86400;self.mono+=10
        replayed=self.sampler(clock_reset_token='verification-a');self.record(replayed)
        self.assertTrue(replayed.snapshot()['clock_quarantined'])
        self.assertEqual(sum(q=='ok' for t,q in self.saved()),3)
        with self.assertRaisesRegex(ValueError,'clock'):
            export_csv(self.root/'raw.sqlite',output)
        self.assertEqual(output.read_bytes(),previous)

    def test_clock_return_to_original_offset_recovers_same_boot(self):
        sampler=self.sampler();self.record(sampler)
        self.wall+=8*86400;self.mono+=10;self.record(sampler)
        self.wall=1806440420.;self.mono+=10
        restored=self.sampler();self.record(restored)
        self.assertEqual(restored.snapshot()['last_quality'],'ok')
        self.assertEqual(sum(q=='ok' for t,q in self.saved()),2)

    def test_owner_write_interruption_recovers_on_next_export(self):
        self.record(self.sampler())
        output=self.root/'out.csv'
        def interrupted(value,stream,*args,**kwargs):
            stream.write('{');raise OSError('simulated disk full')
        with patch('src.routine_sampling.json.dump',side_effect=interrupted):
            with self.assertRaises(OSError):export_csv(self.root/'raw.sqlite',output)
        result=export_csv(self.root/'raw.sqlite',output)
        self.assertEqual(result['exported'],1)
        self.assertTrue(output.exists())

    def test_validated_state_order_does_not_change_dataset_ownership(self):
        self.record(self.sampler())
        reordered=self.sampler(validated_states=['sitting','standing'])
        self.record(reordered)
        self.assertEqual(export_csv(self.root/'raw.sqlite',self.root/'out.csv')['exported'],1)

    def test_legacy_order_hash_and_existing_csv_owner_remain_usable(self):
        sampler=self.sampler();self.record(sampler)
        legacy=next(value for value in sampler._signatures if value!=sampler.signature)
        with closing(sqlite3.connect(self.root/'raw.sqlite')) as connection:
            connection.execute('UPDATE metadata SET signature=?',(legacy,));connection.commit()
        output=self.root/'out.csv';export_csv(self.root/'raw.sqlite',output)
        self.record(self.sampler(validated_states=['sitting','standing']))
        self.assertEqual(export_csv(self.root/'raw.sqlite',output)['exported'],1)
        with closing(sqlite3.connect(self.root/'raw.sqlite')) as connection:
            self.assertEqual(connection.execute('SELECT signature FROM metadata').fetchone()[0],legacy)


if __name__=='__main__':unittest.main()
