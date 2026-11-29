# 真实作息记录点实施计划

> **For agentic workers:** Use superpowers:executing-plans; implement with test-driven-development and request an independent final code review.

**Goal:** 从现有检测循环采集真实时间、区域和姿态，隔离保存质量信息，导出兼容现有规则的 CSV。

**Architecture:** 独立记录线程每 10 秒保存最新成功推理的不可变摘要到 SQLite。检测线程不执行磁盘操作。未知、缺失、过旧及未验证的观察不导出为正常作息；CSV 保持 timestamp,zone,state 和五分钟对齐约定，以临时文件原子替换供 PR #39 的 RoutinePeer 读取。

**Tech Stack:** Python 3.9+ 标准库，SQLite，现有 YOLO 关键点；不新开识别模型。

**Spec:** 本次对话用户确认的五步方案、docs/issue-29-local-model-guidelines.md、docs/personalization-message-format-v5.md。

## Global Constraints

- 在独立 wip/codex-20261129-routine-sampling 分支，基于 PR #39 的 d9e74fb，不合并其他分支到 zy；通过 PR 交付，不自行合并。
- 不修改规则阈值、个人基线、v5 协议、生产 care 模式及 MQTT 告警。
- 真实作息、区域标定、人脸标签及数据库仅存私有目录；公开证据只含技术汇总，不含采样时序、照片或个人身份。
- 现有 is_sitting 是静止代理，不作为姿态事实；新增保守关键点几何分类，缺少证据时 unknown。姿态逐项现场未验前禁止导出对应状态。
- 区域通过明确配置的归一化矩形与人体框底边中点映射；缺少标定、重叠、多人与身份不确定时不得伪造区域。
- 当前设备无人员：完成真实空场/采样/故障验证；真人动作、空间标定和长稳属于需现场配合的验收，不以合成替代。

## Review Focus

1. 旧帧、推理暂停与墙钟跳变不能伪造连续有效数据。
2. 五分钟格式与事件 TTL 保持兼容，不补造断电期间采样。
3. 磁盘故障/锁库/慢导出不能阻塞检测循环；最新摘要有界。
4. 状态判断不能把静止、跌倒或关键点遮挡强行解释为坐/躺。
5. 重启、重复导出、配置变更、路径冲突不得覆盖真实数据或混合不同标定。

### Task 1: 采样、保存与导出

**Files:** src/routine_sampling.py; tools/export_routine_samples.py; test_routine_sampling.py

**Interfaces:** RoutineSampler(config).observe(alerts, frame_shape, *, monotonic_at); start(); close(); snapshot(); export_csv(db, output, start, end).

- [ ] 写失败测试：姿态/区域、身份、无人员/过旧、五分钟过滤、原子导出、重启去重、配置作用域、写失败隔离。
- [ ] 运行失败测试，确认缺少模块。
- [ ] 实现保守摘要、单槽最新状态、独立记录线程、SQLite、只读导出与命令行。
- [ ] 运行专项并核对旧规则真实接口兼容；更新文档并提交。

### Task 2: 检测接入与板端验证

**Files:** src/ascend_board_server.py; src/ascend_main_other.py; tools/routine_sampling_release.py; test_routine_sampling_integration.py; docs/board-routine-sampling.md; docs/修改记录/协作/STATUS-codex.md; docs/修改记录/协作/TASKS.md

**Interfaces:** 环境变量 AI_GUARDIAN_ROUTINE_CONFIG 可选启用；默认关闭，检测成功后 observe，关机 close；/api/stats 仅输出无个人信息的运行计数。

- [ ] 写失败测试：AST 提取实际接入函数，已验收状态白名单、初始化/观察/关闭失败隔离、正确推理时机。
- [ ] 实现最小服务接线；运行采样、规则、板端服务相关回归。
- [ ] 独立审查后修复阻断项，提交并 push/PR；板端只在新私有实验目录验证，先备份并核对部署差异，不替换未核对的生产文件。
- [ ] 真实空场采样、过旧故障、SQLite/导出兼容、资源与服务前后核对；有人/标定/长稳不足时如实保留。
- [ ] 更新验收记录与协作状态，提交、推送 PR，不自动合并或发布 issue 评论。
