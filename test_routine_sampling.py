"""Record actual observations; never turn missing evidence into normal routine."""
from datetime import datetime, timezone
from contextlib import closing
from pathlib import Path
import csv
import sqlite3
import tempfile
import time
import unittest

from src.routine_sampling import RoutineSampler, classify_pose, export_csv
from tools import late_wakeup_demo as replay
from tools import routine_alert_demo as routine


def pose(state):
    points = [[0., 0., 0.] for _ in range(17)]
    for shoulder, hip, knee, ankle, x in ((5, 11, 13, 15, 100), (6, 12, 14, 16, 140)):
        coords = {'standing': [(x, 60), (x, 150), (x, 230), (x, 310)],
                  'sitting': [(x, 60), (x, 150), (x+80, 150), (x+80, 230)],
                  'lying': [(50, x), (150, x), (230, x), (310, x)]}[state]
        for index, (px, py) in zip((shoulder, hip, knee, ankle), coords):
            points[index] = [px, py, .95]
    return points


class SamplingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = {'db_path': str(self.root/'raw.sqlite'), 'target_face_label': 'known:test',
                       'zones': {'living_room': [0, 0, 1, 1]}, 'validated_states': ['sitting','standing']}
        self.wall = 1806440400.0  # a five-minute boundary
        self.mono = 100.

    def sampler(self, **changes):
        config = {**self.config, **changes}
        return RoutineSampler(config, wall_clock=lambda: self.wall, monotonic=lambda: self.mono)

    def alert(self, state='sitting', **changes):
        return {'face_label': 'known:test', 'box': [60, 20, 260, 350],
                'kpts': pose(state), 'is_sitting': False, **changes}

    def record(self, sampler, alerts=None):
        sampler.observe([self.alert()] if alerts is None else alerts, (480, 640, 3), monotonic_at=self.mono)
        return sampler.record_once()

    def test_pose_geometry_not_legacy_stationary_flag(self):
        for state in ('standing', 'sitting', 'lying'):
            self.assertEqual(classify_pose(self.alert(state)), state)
        self.assertEqual(classify_pose({'is_sitting': True}), 'unknown')
        self.assertEqual(classify_pose(self.alert(kpts=[[0, 0, .1]]*17)), 'unknown')
        self.assertEqual(classify_pose(self.alert(fall_raw=True)), 'unknown')
        self.assertEqual(classify_pose(self.alert(status='FALL DETECTED')), 'unknown')

    def test_real_numpy_keypoint_scalars_are_supported(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('numpy only required on the actual detection host')
        self.assertEqual(classify_pose(self.alert(kpts=np.array(pose('sitting'), dtype=np.float32))), 'sitting')

    def test_bad_new_frame_invalidates_previous_good_pose(self):
        sampler = self.sampler()
        self.record(sampler)
        self.wall += 10
        self.mono += 10
        self.record(sampler, [self.alert(kpts=None)])
        self.assertNotEqual(sampler.snapshot()['last_quality'], 'ok')
        self.wall += 10
        self.mono += 10
        points = [[x+10000,y+10000,c] for x,y,c in pose('sitting')]
        self.record(sampler, [self.alert(kpts=points)])
        self.assertNotEqual(sampler.snapshot()['last_quality'], 'ok')

    def test_clock_jump_preserves_history_and_quarantines_following_ticks(self):
        sampler = self.sampler()
        self.record(sampler)
        self.wall += 8*86400
        self.mono += 10
        self.record(sampler)
        self.assertEqual(sampler.snapshot()['last_quality'], 'clock_jump')
        self.wall += 10
        self.mono += 10
        self.record(sampler)
        self.assertEqual(sampler.snapshot()['last_quality'], 'clock_jump')
        with closing(sqlite3.connect(self.root/'raw.sqlite')) as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM samples WHERE quality='ok'").fetchone()[0],1)
        with self.assertRaisesRegex(ValueError,'clock'):
            export_csv(self.root/'raw.sqlite', self.root/'out.csv')

    def test_csv_destination_ownership_prevents_overwriting_other_files_or_datasets(self):
        self.record(self.sampler())
        output = self.root/'config.csv'
        output.write_text('{"private_configuration": true}')
        with self.assertRaises(ValueError):
            export_csv(self.root/'raw.sqlite', output)
        self.assertTrue(output.read_text().startswith('{'))
        output = self.root/'owned.csv'
        export_csv(self.root/'raw.sqlite', output)
        other = self.sampler(db_path=str(self.root/'other.sqlite'), target_face_label='known:other')
        self.record(other, [self.alert(face_label='known:other')])
        with self.assertRaises(ValueError):
            export_csv(self.root/'other.sqlite', output)

    def test_only_individually_accepted_states_can_drive_rules(self):
        sampler = self.sampler(validated_states=['sitting','standing'])
        self.record(sampler, [self.alert('lying')])
        self.assertEqual(sampler.snapshot()['last_quality'], 'pose_unvalidated')

    def test_explicit_single_person_trial_ignores_face_but_keeps_scene_and_pose_gates(self):
        sampler = self.sampler(identity_policy='single_person')
        self.record(sampler, [self.alert(face_label='pending')])
        self.assertEqual(sampler.snapshot()['last_quality'], 'ok')
        self.wall += 10; self.mono += 10
        self.record(sampler, [self.alert(face_label='stranger')])
        self.assertEqual(sampler.snapshot()['last_quality'], 'ok')
        self.wall += 10; self.mono += 10
        self.record(sampler, [])
        self.assertEqual(sampler.snapshot()['last_quality'], 'no_person')
        self.wall += 10; self.mono += 10
        self.record(sampler, [self.alert(),self.alert()])
        self.assertEqual(sampler.snapshot()['last_quality'], 'multiple_people')
        self.wall += 10; self.mono += 10
        self.record(sampler, [self.alert(face_label='pending', kpts=[])])
        self.assertEqual(sampler.snapshot()['last_quality'], 'pose_unknown')
        self.assertEqual(sampler.snapshot()['identity_policy'], 'single_person')

    def test_identity_policy_is_explicit_and_changes_database_scope(self):
        with self.assertRaises(ValueError):
            self.sampler(identity_policy='automatic')
        self.record(self.sampler())
        with self.assertRaisesRegex(ValueError, 'configuration'):
            self.sampler(identity_policy='single_person').record_once()

    def test_horizontal_extended_legs_are_not_standing(self):
        points = pose('sitting')
        for knee,ankle in ((13,15), (14,16)):
            points[ankle] = [points[knee][0]+80, points[knee][1], .95]
        self.assertEqual(classify_pose(self.alert(kpts=points)), 'unknown')

    def test_front_facing_seated_projection_with_nearly_straight_knee(self):
        # Synthetic frontal projection: foreshortened thigh, visible vertical shin.
        points = [[0.,0.,0.] for _ in range(17)]
        for indices,coords in (
                ((5,11,13,15), ((100,40),(90,140),(86,180),(88,290))),
                ((6,12,14,16), ((140,40),(145,140),(115,180),(111,290)))):
            for index,(x,y) in zip(indices,coords):points[index]=[x,y,.95]
        self.assertEqual(classify_pose(self.alert(kpts=points)), 'sitting')
        sampler=self.sampler(identity_policy='single_person')
        self.record(sampler,[self.alert(kpts=points,face_label='pending')])
        self.assertEqual(sampler.snapshot()['last_quality'],'ok')

    def test_ambiguous_short_projected_thigh_does_not_default_to_standing(self):
        points=pose('standing')
        for hip,knee,ankle in ((11,13,15),(12,14,16)):
            points[knee][1]=points[hip][1]+60
            points[ankle][1]=points[knee][1]+100
        self.assertEqual(classify_pose(self.alert(kpts=points)),'unknown')

    def test_frontal_and_side_evidence_cannot_be_mixed_between_legs(self):
        points=pose('sitting')
        for index,(x,y) in zip((5,11,13,15),((100,40),(90,140),(86,180),(88,290))):
            points[index]=[x,y,.95]
        self.assertEqual(classify_pose(self.alert(kpts=points)),'unknown')

    def test_frontal_ratio_boundaries_and_one_ambiguous_side(self):
        def sample(left,right):
            points=pose('standing')
            for indices,ratio,x in (((5,11,13,15),left,100),((6,12,14,16),right,140)):
                for index,y in zip(indices,(50,150,150+100*ratio,250+100*ratio)):
                    points[index]=[x,y,.95]
            return self.alert(kpts=points)
        for left,right,expected in ((.55,.55,'sitting'),(.551,.551,'unknown'),
                                    (.699,.699,'unknown'),(.7,.7,'standing'),
                                    (.55,.6,'unknown'),(.55,.7,'unknown')):
            self.assertEqual(classify_pose(sample(left,right)),expected,(left,right))

    def test_frontal_sitting_with_collapsed_thigh_projection(self):
        points = pose('standing')
        # Projected knee can overlap its hip when looking at a seated person.
        # Both full shoulder/hip/ankle chains must still agree.
        for indices,x in (((5,11,13,15),100),((6,12,14,16),140)):
            for index,(px,py) in zip(indices,((x,50),(x,150),(x+2,145),(x+5,250))):
                points[index]=[px,py,.95]
        self.assertEqual(classify_pose(self.alert(kpts=points)), 'sitting')
        # Zero projected thigh length is valid only with the remaining chain.
        points[13] = points[11][:]
        self.assertEqual(classify_pose(self.alert(kpts=points)), 'sitting')
        points[15][2] = .2
        self.assertEqual(classify_pose(self.alert(kpts=points)), 'unknown')

    def test_collapsed_projection_cannot_mix_with_side_seated_evidence(self):
        points = pose('sitting')
        for index,(x,y) in zip((5,11,13,15),((100,50),(100,150),(100,150),(100,250))):
            points[index]=[x,y,.95]
        self.assertEqual(classify_pose(self.alert(kpts=points)), 'unknown')

    def test_side_seated_raised_knees_need_horizontal_thighs_and_vertical_shins(self):
        points = pose('standing')
        for indices,x in (((5,11,13,15),150),((6,12,14,16),190)):
            for index,(px,py) in zip(indices,((x,60),(x,150),(x-80,110),(x-80,210))):
                points[index]=[px,py,.95]
        self.assertEqual(classify_pose(self.alert(kpts=points)), 'sitting')
        # A diagonal lower leg is not the same raised-knee evidence.
        points[15][0] += 50
        self.assertEqual(classify_pose(self.alert(kpts=points)), 'unknown')

    def test_pose_algorithm_change_requires_new_database_scope(self):
        from unittest.mock import patch
        with patch('src.routine_sampling.POSE_ALGORITHM',1):
            self.record(self.sampler())
        with self.assertRaisesRegex(ValueError,'configuration'):
            self.sampler().record_once()

    def test_worker_storage_initialization_never_runs_on_starting_thread(self):
        from unittest.mock import patch
        import threading
        sampler = self.sampler()
        current = threading.get_ident()
        real_connect = sampler._connect
        seen = []
        def connect():
            seen.append(threading.get_ident())
            return real_connect()
        with patch.object(sampler, '_connect', side_effect=connect):
            sampler.start()
            time.sleep(.1)
            sampler.close()
        self.assertTrue(seen)
        self.assertNotIn(current, seen)

    def test_raw_record_and_legacy_csv_reader(self):
        sampler = self.sampler()
        self.record(sampler)
        output = self.root/'observations.csv'
        report = export_csv(self.root/'raw.sqlite', output)
        rows = replay.read_samples(output)
        self.assertEqual(len(rows), 1)
        self.assertEqual(next(iter(rows.values())).state, 'sitting')
        self.assertEqual(next(iter(rows.values())).zone, 'living_room')
        self.assertEqual(report['exported'], 1)
        self.assertNotIn('known:test', output.read_text())

    def test_unknowns_are_audited_but_not_exported(self):
        cases = [([], 'no_person'), ([self.alert(face_label='pending')], 'identity_unknown'),
                 ([self.alert(), self.alert()], 'multiple_people'),
                 ([self.alert(kpts=[])], 'pose_unknown')]
        for index, (alerts, quality) in enumerate(cases):
            self.wall += 300
            self.mono += 300
            sampler = self.sampler()
            self.record(sampler, alerts)
            self.assertEqual(sampler.snapshot()['last_quality'], quality, index)
        report = export_csv(self.root/'raw.sqlite', self.root/'out.csv')
        self.assertEqual(report['exported'], 0)
        self.assertEqual(report['omitted'], 4)

    def test_stale_and_wall_clock_jump_not_backfilled(self):
        sampler = self.sampler()
        sampler.observe([self.alert()], (480, 640, 3), monotonic_at=self.mono)
        self.mono += 300
        self.wall += 300
        sampler.record_once()
        self.assertEqual(sampler.snapshot()['last_quality'], 'stale')
        self.wall += 300
        sampler.record_once()
        self.assertEqual(sampler.snapshot()['last_quality'], 'clock_jump')
        with self.assertRaisesRegex(ValueError,'clock'):
            export_csv(self.root/'raw.sqlite', self.root/'out.csv')

    def test_unvalidated_pose_unmapped_and_overlap_do_not_export(self):
        for index, (changes, quality) in enumerate((({'validated_states': []}, 'pose_unvalidated'),
                                 ({'zones': {}}, 'zone_unknown'),
                                 ({'zones': {'bed': [0,0,1,1], 'living_room': [0,0,1,1]}}, 'zone_unknown'))):
            self.wall += 300
            database = self.root/f'case-{index}.sqlite'
            sampler = self.sampler(db_path=str(database), **changes)
            self.record(sampler)
            self.assertEqual(sampler.snapshot()['last_quality'], quality)
            self.assertEqual(export_csv(database, self.root/f'out-{index}.csv')['exported'], 0)

    def test_restart_is_idempotent_and_config_cannot_mix(self):
        self.record(self.sampler())
        self.record(self.sampler())
        self.assertEqual(export_csv(self.root/'raw.sqlite', self.root/'out.csv')['exported'], 1)
        with self.assertRaisesRegex(ValueError, 'configuration'):
            self.sampler(target_face_label='known:other').record_once()

    def test_non_boundary_rows_never_get_floored_into_five_minutes(self):
        self.wall += 10
        self.record(self.sampler())
        self.assertEqual(export_csv(self.root/'raw.sqlite', self.root/'out.csv')['exported'], 0)

    def test_disk_error_and_locked_database_do_not_block_observe(self):
        sampler = self.sampler()
        self.record(sampler)
        with closing(sqlite3.connect(self.root/'raw.sqlite')) as locked:
            locked.execute('BEGIN EXCLUSIVE')
            self.wall += 10
            begin = time.monotonic()
            sampler.observe([self.alert()], (480, 640, 3), monotonic_at=self.mono)
            self.assertLess(time.monotonic()-begin, .1)
            self.assertFalse(sampler.record_once())
            self.assertEqual(sampler.snapshot()['write_errors'], 1)

    def test_export_rejects_database_destination_and_preserves_output_on_error(self):
        self.record(self.sampler())
        with self.assertRaises(ValueError):
            export_csv(self.root/'raw.sqlite', self.root/'raw.sqlite')
        output = self.root/'existing.csv'
        output.write_text('sentinel')
        with self.assertRaises((ValueError, sqlite3.Error)):
            export_csv(self.root/'missing.sqlite', output)
        self.assertEqual(output.read_text(), 'sentinel')

    def test_invalid_config_and_nonfinite_geometry(self):
        for changes in ({'interval_seconds': 0}, {'interval_seconds': float('nan')},
                        {'zones': {'living_room': [-1, 0, 1, 1]}}, {'validated_states': 'yes'},
                        {'target_face_label': 'pending'}):
            with self.assertRaises(ValueError):
                self.sampler(**changes)
        sampler = self.sampler()
        self.record(sampler, [self.alert(box=[0, 0, float('nan'), 300])])
        self.assertEqual(sampler.snapshot()['last_quality'], 'zone_unknown')

    def test_worker_runs_closes_and_retention_bounds_storage(self):
        sampler = self.sampler(retention_days=1)
        self.record(sampler)
        self.wall += 2*86400
        self.mono += 2*86400
        self.record(sampler)
        with closing(sqlite3.connect(self.root/'raw.sqlite')) as connection:
            self.assertEqual(connection.execute('SELECT count(*) FROM samples').fetchone()[0], 1)
        sampler.start()
        sampler.close()
        self.assertFalse(sampler.snapshot()['running'])

    def test_export_drives_actual_rule_and_missing_evidence_breaks_episode(self):
        self.wall = datetime(2026, 11, 29, 13, tzinfo=replay.LOCAL_TZ).timestamp()
        sampler = self.sampler()
        for index in range(25):
            self.record(sampler)
            self.wall += 300
            self.mono += 300
        output = self.root/'observations.csv'
        export_csv(self.root/'raw.sqlite', output)
        alerts = routine.detect(replay.read_samples(output), datetime.min.time().replace(hour=7))
        self.assertEqual([alert['alert_type'] for alert in alerts], ['daytime_inactivity'])
        # Removing one observed snapshot must not interpolate a continuous stay.
        with closing(sqlite3.connect(self.root/'raw.sqlite')) as connection:
            connection.execute('UPDATE samples SET quality=? WHERE timestamp=?', ('no_person', int(self.wall-900)))
            connection.commit()
        export_csv(self.root/'raw.sqlite', output)
        self.assertEqual(routine.detect(replay.read_samples(output), datetime.min.time().replace(hour=7)), [])


if __name__ == '__main__':
    unittest.main()
