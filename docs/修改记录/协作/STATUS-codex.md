# Codex 状态

> 由 Codex 维护；DeepSeek 不代写。
> 只保留最近 3 条，最新在上；更早条目移到 `archive/YYYY-MM/`。
> 格式见 `TEMPLATE.md`。

## 2026-12-03 · codex · T-20261203-03 · PR42 CI测试依赖补齐

- 分支wip/codex-20261203-public-scene-validation；修复5a8589a；原PR #42，未新建PR或合并，不改板端代码/配置。
- CI 47071151680在head6ec628f失败：unittest discover的3个新增回放模块导入cv2时报ModuleNotFoundError；552项中3导入错误、10条件跳过。
- 新建无系统包继承的Python3.11.15隔离环境，仅安装原验证依赖后复现3导入错误；补opencv-python-headless==4.10.0.84后13回放测试通过，uv pip check确认15包兼容。
- 仅requirements-care-validation.txt新增无界面OpenCV固定版本；保留numpy1.26.4，现有CI已安装并缓存该清单。无测试跳过/删断言/改检测逻辑，也不在板端安装pip OpenCV。
- 影响验证依赖、报告CI补验段及自己的协作记录；推送后在同PR核验完整Python CI，最终结果以PR #42 Checks为准，不把本机专项当作远端全量结果。
- 原始场景/板端模型回放代码未变，已通过的设备测试不重复。现场/泛化与退出清理等原有未验范围保持。

## 2026-12-03 · codex · T-20261203-02 · 时钟恢复与4例坐姿漏记修复已部署受控试采

- 分支wip/codex-20261203-public-scene-validation；代码33185a7、证据/定位修复c3626bd，基于zy@b0dc137；用户重连授权继续修复。已push独立分支，不合并其他分支。
- 远端Issue29/评论及分工SHA核对无变化。备份实际3源码、私有配置/单元/CSV归属及一致性DB；只更换routine_sampling.py及采样私有配置，检测器/服务端哈希不变。
- 已合并恢复代码先跑板端44回归与副本迁移，再独立核时/一次性私有标识解除clock_jump；升级前1531条逐条保留，完整性ok。
- 实际板端OM与本机文件哈希不同，隔离进程查询真实输入float32/NCHW/4915200bytes，抽取部署纯函数，不import生产检测模块/替换相机/发布事件；按1FPS并行并设健康门禁。
- v3正面短投影与抬膝侧坐，先RED后GREEN，版本进入归属签名。旧30项已见回归：站7/7、坐0/4→4/4、其余13原始+6合成拒绝。新增14项9匹配、4弯腰/蹲判站、1暗光坐姿未检出，新旧OM逐项一致，限制保留。
- 59本机通过；板端47系统Py3.10+12 SDK Py3.9通过，额外v2→v3归属隔离专项通过。独立审查无阻断；P3定位返回值已修，新增1项定位拒绝测试与原2输入契约测试本机/板端通过，并更新最终44项NPU回放证据。
- 代码push后切新v3试采库/CSV，旧1643条保留；最终active/NRestarts0、7.4～7.6FPS、相机MQTT在线，零写/导出错误、clock_quarantined false、care off。现场为no_person，不冒称真人新算法验收。
- 切换时旧进程停止超过30秒，被systemd结束；首次部署驱动15秒等待超时已处理，确认退出/代码未改后完成部署。既有清理退出问题未修，不隐瞒为正常优雅停止。
- 影响src/routine_sampling.py、姿态/输入定位测试、tools/board_public_scene_replay.py及报告/公开聚合证据；私有库/配置/校时标识/素材/模型不入库。
- 报告docs/board-scene-fix-results-2026-12-03.md；证据docs/public-scenes/2026-12-03-resume/；草稿PR #42（https://github.com/zmuxuny/ai-guardian-star/pull/42）交付，不自行合并。
- 未验/下一步：暗光与弯腰/蹲泛化、退出清理、现场新算法/真实长时规则及报警；持续受控试采，无需用户重复表演动作。

## 2026-12-03 · codex · T-20261203-01 · 公开场景本机回放完成，设备验证受断链阻塞

- 分支wip/codex-20261203-public-scene-validation，基于zy@b0dc137；实现/证据提交9edc85e86ddef299e8b1a82006c8482f05249e18，本次修正证据换行归一化以保存冻结字节哈希；仅本地提交，未提新PR、未合并或部署。
- 用户外出授权自行找场景检测及排查。URFD官方17段素材仅存仓库外；首次推理前冻结30项标签（AI逐帧观察，非官方站坐/用户真值），整幅测试living_room、single_person、不评人脸。
- 复用生产纯函数与真实RoutineSampler/export_csv，ONNX CPU参考不等于板端OM。原始画面24项：站7/7接纳，坐0/4接纳，其余13项拒绝；合成空白/遮挡/双人6项拒绝。拒绝不算躺姿/跌倒识别成功。
- 17段顺序回放105.133秒、解码3154帧/推理529次/109采样；54ok、32pose_unknown、20no_person、3zone_unknown。CSV0行因为短片未到下一5分钟节点；无循环/拉长/补齐，不证明真实长时规则。
- dev正面坐姿髋膝塌缩；另取官方640×480原始PNG仍unknown，不擅自放宽阈值。顺序回放唯一接纳坐姿adl11f180经事后看图确认，非新独立评分样本。
- 44原采样/恢复/发布/集成+7新单帧+3新顺序测试通过；编译/diff与结果/标签/源码/素材hash重算通过。生产src无变更，模型/素材/图像/真配置/真库未入版本控制。
- 板端早先约7.4FPS、服务在线但clock_jump；随后6022无监听/转发拒绝，ICS网口Disconnected且无板端邻居。不能确认断电/网络移动原因，未执行设备写入。
- 报告docs/public-scene-validation-2026-12-03.md，证据docs/public-scenes/2026-12-03/，可复用tools/public_scene_replay.py与public_sequence_replay.py。
- 未解决/下一步：网络恢复后备份并部署已合并的采样时钟恢复、同款OM回放；补可靠坐姿证据与新冻结测试集；持续真实历史/区域及规则验证。用户无需再表演动作。
