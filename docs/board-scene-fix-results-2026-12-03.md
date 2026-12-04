# 板端时钟与公开坐姿场景修复结果

2026-12-03，分支 `wip/codex-20261203-public-scene-validation`；修复代码提交 `33185a7`。用户恢复连接后授权继续处理此前两个未解决项。

## 当前结果

- **采样时钟已恢复**：部署此前已合并的持久化恢复代码，经独立核时、私有一次性校时标识解除隔离。升级前1531条记录逐条核对保留，SQLite完整性为ok。
- **4个已知坐姿漏记反例已修复并部署受控试采**：板端现用OM由0/4改为4/4坐姿接纳，7个站姿保持正确；其余13个原始画面及6个合成扰动没有新增错误接纳。这30项已参与诊断，属于已见回归，不能称作独立泛化准确率。
- 板端最终复查相机/MQTT在线、7.4～7.6FPS，采样写入与导出错误均0，时钟未隔离，服务active、NRestarts0。当前为single_person受控试采、care off。
- **仍有限制**：新增14项中9项与人工预期一致，4个弯腰/蹲姿样本被判为站姿，1个极暗坐姿样本未检出人。旧版和新版在这14项上逐项输出完全一致，属于仍存在的模型/姿态边界，不因本次修复而消失。

## 根因及修改

此前本机ONNX仅作参考。本次发现板端实际 `best.om` SHA256为 `3521835ffa0cc4d68990d37204ead5ca43b9722d8a5917ec21f28b82df9a0a87`，与工作区OM不同，不能将本机结果直接当作部署等效证明。因此使用实际部署模型及部署源码的纯函数在隔离进程重新推理。

SDK元数据确认单输入float32、NCHW、1×3×640×640、4915200字节。输入形状、格式、dtype和字节数必须一致，禁止依赖SDK的“仅警告但继续执行”。模型输出再经原NMS、坐标还原、结构跌倒门禁和真实RoutineSampler进入临时库。没有导入生产检测模块，没有打开额外相机/人脸/音频/MQTT，也没有把公开视频写入真实历史。

姿态修复分两项，均先以合成几何测试复现失败再修改：

1. 正面坐姿中髋膝可以投影近重合。保留躯干、小腿长度和双侧一致要求，允许短大腿投影；长度不足时不计算没有意义的膝角，不让此类几何进入站姿、侧坐或躺姿的角度判据。
2. 低座/抬膝侧坐可能投影为45～65度的锐角。新增同时要求水平大腿、近垂直小腿、比例约束和双侧共同证据的专用分支；未简单扩大通用侧坐角度，也不混用两腿不同类型的证据。

算法版本改为3，进入归属签名；因此新建v3数据库及CSV，v2历史不回写。切换前旧数据域共1643条，最终复查仍为1643条并保留私有备份。新库已持续落点，现场此时为未检测到人；这不代替新算法的真人坐站验收。lying继续不开放，人脸识别模块未改。

## 板端实际模型证据

来源沿用[URFD官方数据集](https://fenix.ur.edu.pl/~mkepski/ds/uf.html)，CC BY-NC-SA 4.0非商业学术使用。新增源URL、哈希见 [fresh-sources.json](public-scenes/2026-12-03-resume/fresh-sources.json)。不分发视频、图像或模型。引用：Kwolek & Kepski, *Human fall detection on embedded platform using depth maps and wireless accelerometer*, Computer Methods and Programs in Biomedicine 117(3), 2014, 489–501。

- 旧30项清单保持冻结原件；新版回放时统一标记seen_regression。旧版板端结果：[summary](public-scenes/2026-12-03-resume/om-v2-original-summary.json)、[逐项结果](public-scenes/2026-12-03-resume/om-v2-original-frames.jsonl)。
- 新增14项在首次推理前冻结，候选源码哈希同时写入：[fresh-manifest.json](public-scenes/2026-12-03-resume/fresh-manifest.json)。由AI逐帧观察标注，非官方站坐真值或用户现场确认；过渡姿态本身也存在标注不确定性，需独立复核，不能事后改标签掩盖不一致。
- 最终44项板端实推理：[组合清单](public-scenes/2026-12-03-resume/combined-manifest.json)、[summary](public-scenes/2026-12-03-resume/om-v3-final-summary.json)、[逐项结果](public-scenes/2026-12-03-resume/om-v3-final-frames.jsonl)。并行在线FPS最低7.4、最高7.6。
- 新14项旧版板端对照：[summary](public-scenes/2026-12-03-resume/om-v2-fresh-summary.json)、[逐项结果](public-scenes/2026-12-03-resume/om-v2-fresh-frames.jsonl)。新版没有改变这14项输出。5项未达预期为adl14f210、adl15f246、adl18f237、adl28f75、adl29f74，帧号均零基。

不将unknown/no_person算作躺姿或跌倒识别正确，不将短片回放算作两小时真实作息。区域仍为测试整幅living_room，不证明床区/卫生间标定；没有开启规则报警、通知家属或发布Issue评论。

## 备份、部署与回退

私有备份位于板端 `/root/guardian-scene-lab/20261203-resume-01/backup`，包含实际部署源码、私有配置、服务单元、CSV归属与一致性SQLite快照；该目录不入库。已核对检测器/服务端两文件哈希全程未变，只更新 `routine_sampling.py` 和采样私有配置。

先在数据库副本上复现旧库隔离并验证核时后恢复，再部署已合并的时钟恢复。坐姿候选完成本机及板端测试、实际OM回放、独立分支push后，才切换受控试采。最终模块SHA256为 `b7adb4caacc1eb5e0b9865181cc41480869aabe08a8604d5d8ed27ba04ab699e`。

切换v3时，旧进程未在服务的30秒停止时限内退出，systemd以SIGKILL结束旧进程；首次部署驱动的15秒等待也因此超时。确认进程已退出、源码尚未变化后完成部署，重新启动并核实在线。未声称该既有退出清理问题已修复；后续升级应按systemd实际停止时限等待并保留失败回退，不能依赖15秒固定等待。

v3回退可恢复 `backup/pre-v3/` 的模块和配置，指向保留的v2库；不覆盖新试采库。若回退到尚无持久化时钟表的旧模块，则必须同时恢复升级前匹配的SQLite/配置/归属快照，不能让旧模块直接打开新表。最终状态与保留计数见 [final-health.json](public-scenes/2026-12-03-resume/final-health.json)。

## 检查及后续

- 本机59项通过；板端47项采样/恢复/发布/集成在系统Python3.10通过，12项回放/输入契约测试在服务SDK环境Python3.9通过，日志见 [board-tests.txt](public-scenes/2026-12-03-resume/board-tests.txt)。旧demo使用Python3.10联合类型注解，不虚称所有测试都在SDK Python3.9运行。
- v2→v3数据域拒绝混用专项通过，编译、diff及证据哈希重算通过。生产配置、真实库、校时标识、密钥和素材未提交。
- 独立审查无P0/P1/P2阻断；发现的P3视频定位返回值未检查已修复。新增1项拒绝定位时禁止读帧的回归，连同原2项输入契约测试在本机和SDK环境通过；日志见 [seek-guard-tests.txt](public-scenes/2026-12-03-resume/seek-guard-tests.txt)。最终44项以带定位检查的脚本重新实推理，证据哈希对应交付版本。
- 下阶段仍需改进暗光人体检出和弯腰/蹲姿判别，使用新的独立标注验证；低置信度或证据不足继续拒绝接纳，不通过放低全局阈值冒充修复。长期规则、真实个人基线及现场新算法验收仍分别留证。
- 退出清理超时需要进一步定位检测器/SDK清理路径；本轮未扩展修改服务或检测器。PR交付不代表生产级全场景验收，不自动合并。

## PR #42 CI依赖补验

首次完整CI在提交6ec628f失败（[运行47071151680](https://github.com/zmuxuny/ai-guardian-star/actions/runs/47071151680)）：三个新增回放测试模块导入cv2失败，非姿态断言失败。此前本机和板端环境已带OpenCV，遗漏了CI验证依赖声明。

修复提交5a8589a仅在 `requirements-care-validation.txt` 固定增加 `opencv-python-headless==4.10.0.84`，现有CI已安装并缓存此清单；不改生产/板端依赖，不跳过测试或删除断言。新建不继承系统包的Python3.11环境，原依赖复现3个导入错误，补齐依赖后13项回放测试通过，包兼容检查通过。完整远端结果以 [PR #42 Checks](https://github.com/zmuxuny/ai-guardian-star/pull/42/checks) 为准，本机专项结果不等于远端全量通过。
