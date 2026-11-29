# 板端真实作息采样与验收

本实现接收检测循环的成功推理结果，每 10 秒保存一条私有 SQLite 记录，不增加识别模型，也不发送 MQTT、问候或报警。默认不启用，环境变量 `AI_GUARDIAN_ROUTINE_CONFIG` 指向私有 JSON 后才启动独立记录线程。当前现场只有客厅类区域，床区、卫生间规则不能以此验收。

## 私有配置

以下均为占位符。真实身份标签、配置、SQLite 和 CSV 放仓库外、仅设备管理员可读的目录。

```json
{
  "db_path": "/private/routine/pilot-v1.sqlite",
  "target_face_label": "known:replace-me",
  "interval_seconds": 10,
  "retention_days": 7,
  "pose_validated": false,
  "zones": {"living_room": [0.0, 0.0, 1.0, 1.0]}
}
```

客厅整幅画面映射仅适用于现场确认整个有效画面都属于该区域的配置。矩形是相对画面宽高的归一化坐标，以人体框底边中点映射；超出画面、无匹配或多个匹配记未知。视角、摄像头位置或场景变化后重新标定，不能继续沿用旧区域。

`target_face_label` 必须明确绑定一位已登记人员；多人、未知身份和无人不写成正常目标人作息。现有 `is_sitting` 基于静止框计时，不是真实坐姿，本实现不使用它。姿态依据双侧肩髋膝踝关键点可见性与几何关系保守判断，跌倒证据优先转未知。该几何启发式尚须真人验收；`pose_validated=false` 时只留原始技术记录，不导出为规则证据。现场确认坐姿与站姿后开启此开关属于后续验收动作，躺姿需单独测试。

## 保存、质量与故障

原始字段为 `timestamp`（十秒计划采样点，Unix 秒）、`recorded_at`（实际记录墙钟）、`observed_at`（收到推理摘要的墙钟）、`age`（相对成功推理的单调时钟年龄）、`zone`、`state`、`quality`。不存照片、关键点、人脸标签、坐标或人员姓名。数据库通过配置哈希绑定采样对象、区域、姿态算法、验证开关和间隔；修改这些配置须用新数据库及 CSV，避免混合基线。

`quality` 含 `ok`、`no_frame`、`no_person`、`multiple_people`、`identity_unknown`、`zone_unknown`、`pose_unknown`、`pose_unvalidated`、`stale`、`late_sample`、`clock_jump`。推理超过 3 秒、采样晚到超过 1 秒、墙钟与单调时钟增量偏差超过 2 秒时不导出。无人只表示画面没有目标，不代表离家或身体安全。故障期间不补帧、不复制旧状态填洞。

检测线程只保留单槽摘要并立即返回；记录、清理与导出在独立线程执行。SQLite 锁等待最多 50ms，写入失败增加计数；`/api/stats` 的 `routine_sampling` 仅显示运行状态、间隔、验证开关和技术计数，不返回原始作息。默认保留最近七天，删除过期行；文件可能保留可复用页，不承诺立即缩小物理文件。

## 导出及规则接线

现有 gufeng 入口要求表头严格为 `timestamp,zone,state`，时间为带时区的五分钟整点。导出仅选该时刻的 `quality=ok` 行，既不向前取整其他时间，也不补齐缺失。CSV 通过同目录临时文件、fsync 和原子替换发布，读取方只能看到完整快照。

```powershell
python -m tools.export_routine_samples --db /private/routine/accepted.sqlite --output /private/routine/observations.csv --start 2026-11-29T00:00:00+08:00 --end 2026-11-30T00:00:00+08:00
```

需要周期导出时，在已验收配置中增加 `csv_path`，记录线程在五分钟采样点后导出一次；也可以单独运行导出工具。采样格式不修改 v5 的提醒消息。现有 `tools.personalization_routine_peer` 可读取导出文件，命令与固定历史基线约束见 `docs/local-llm/personalization-rule-bridge-2026-11-28.md`。无真实离床历史时不能宣称建立了真实晚起基线。坐姿记录仅支持既有“同一区域坐/躺满两小时”规则，不能等价于没有运动。

## 部署与回退

生产文件包含尚未完全反映在当前分支的设备适配，不可整文件覆盖。`python -m tools.routine_sampling_release --original <备份服务文件> --hooks src/ascend_board_server.py --output <新候选文件>` 只增加四个隔离辅助函数和五处接线，锚点不是唯一匹配时拒绝。先备份实际服务文件、配置及服务单元，核对候选差异/编译/板端测试，再通过独立 PR 交付。板端更新以文件哈希与备份清单为准。

回退：停止采样进程或移除仅本功能的环境变量覆盖，恢复备份服务文件后重启。原始数据库保留私有，不自动删除。关闭采样不改变 care 模式或原告警规则。

## 验收分层

1. 合成关键点与虚拟时钟：姿态、区域、故障、重启与 CSV 驱动原规则，不等于现场正确。
2. 真实空场：采样点持续到达、质量为无人/无观察、CSV 不伪造有效数据、无异常资源影响。
3. 真人现场：已登记单人站立、坐下、站起、离开、遮挡，人工动作时间与私有记录逐项核对；只确认实际测试的状态。
4. 场景与长稳：至少 24–72 小时检查断点/重启/磁盘，随后积累真实历史再评估规则；问候、App、语音与报警独立验收。

本文件描述实现与操作约定；本次实际结果以随 PR 的验收记录为准，不能由测试通过推定现场验收通过。
