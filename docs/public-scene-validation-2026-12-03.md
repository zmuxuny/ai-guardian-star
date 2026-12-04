# 公开场景自主回放检测（2026-12-03）

> 本文保留首次本机回放结果。当天恢复连接后的时钟修复、板端OM复验和坐姿修复，见 [后续板端报告](board-scene-fix-results-2026-12-03.md)。

## 结果与范围

已完成公开素材下载、预期标签冻结、30项单帧检测、17段完整视频顺序采样，以及原始分辨率排查。用户无需再次执行坐站动作。**坐姿跨视角漏记仍未解决；本轮不将结果表述为板端验收通过。**

使用本机已有的项目 `best.onnx`，ONNX Runtime CPU 推理，模型 SHA256 为 `9ebb86b83cc7176bd4c7068c9350174fce41caf70cae07f9df6888bec2be0af0`。其输入为 float32 1×3×640×640，输出为 1×56×8400。未确认与当前设备 `best.om` 的数值等效性，CPU耗时不能代表NPU性能。

复用当前 `zy@b0dc137` 的预处理、NMS、关键点坐标还原、结构跌倒判断及真实 `RoutineSampler`/`export_csv`。通过 AST 只加载三个纯函数及常量，避免导入生产检测模块时初始化相机、音频、人脸或MQTT。身份采用明确的 `single_person` 试验策略，不评估人脸识别。区域统一为整幅测试画面的 `living_room`，不表示已标定真实床区或卫生间。

## 素材及标注

来源：[University of Rzeszow UR Fall Detection Dataset](https://fenix.ur.edu.pl/~mkepski/ds/uf.html)。该数据集包含30段跌倒、40段日常活动，许可为CC BY-NC-SA 4.0，供非商业学术使用。引用：Bogdan Kwolek, Michal Kepski, *Human fall detection on embedded platform using depth maps and wireless accelerometer*, Computer Methods and Programs in Biomedicine 117(3), 2014, 489–501。

本次下载17段，仅在仓库外保留素材，不随代码分发。官方预览MP4为640×240的深度/RGB拼接图，必须先裁取右侧320×240的RGB画面；脚本严格检查尺寸，避免把深度图中的人也算成第二人。原始下载URL及逐文件SHA见 [sources.json](public-scenes/2026-12-03/sources.json)。

站坐标签由AI逐帧观察画面标注，**不是数据集官方站坐真值，也不是用户现场确认**。首次推理之前冻结 [manifest.json](public-scenes/2026-12-03/manifest.json)，SHA256 `73dbe043869d52e5083bc3b446d019308343e5f6b5f29970a1b4b92b6bbb76d3`。按视频划分development/holdout，但人物和房间有重合，不能宣称人物或家庭独立泛化。多帧相邻样本也不视为独立受试者。

## 单帧结果

24项原始画面，另6项明确标记的合成扰动；逐项结果见 [frames.jsonl](public-scenes/2026-12-03/frames.jsonl)，版本、源文件哈希及分组统计见 [summary.json](public-scenes/2026-12-03/summary.json)。

- 直立/行走姿态：7/7接纳为 `standing`，其中development 3项、holdout 4项。这不证明人员静止。
- 稳定坐姿：0/4接纳为 `sitting`，4项均为 `pose_unknown`，属于漏记。包含正面椅子和侧面床沿。
- 弯腰、蹲跪、半躺、倒地局部及暗光：13/13未被接纳为站/坐。其中6项没有检出人，不能将这些结果算作躺姿、跌倒或真实“无人”识别成功。
- 全黑、下半幅遮挡、复制成双人画面的6项合成扰动全部拒绝接纳；对应质量分别为 `no_person`、`pose_unknown`、`multiple_people`。复制画面压缩了身体比例，不替代自然多人或真实遮挡验收。

`pred` 仅在质量为 `ok` 时保留状态，其余统一为 `unknown`；`observed_state`另行保留原观察。拒绝接纳是防止错误作息数据进入规则，不等于识别正确。躺姿仍不开放。单帧 `fall_structure` 也不等于有跟踪、运动证据和持续时间门禁的跌倒告警。

## 坐姿问题排查

development的 `adl-07` 第152帧（零基）确为椅上坐姿，但模型一侧髋膝几乎重合，大腿投影约0.73像素，低于可靠几何长度要求；关键点置信度高并不保证位置正确。

为排除仅由预览视频降采样造成的问题，另按HTTP Range读取官方RGB ZIP中的 `adl-07-cam0-rgb-153.png`（一基文件名，640×480），未下载或分发整个归档。原图仍输出 `unknown`；一侧大腿投影约1.34像素，另一侧膝点还略高于髋点。证据及原图SHA见 [original-resolution-probe.json](public-scenes/2026-12-03/original-resolution-probe.json)。

因此恢复原图分辨率并未解决该反例。没有依据把放宽几何阈值当作可靠修复：正面二维关键点塌缩时，坐、蹲及模型错点存在歧义。此次保持生产算法和阈值，保留可重复反例。后续需要补充座椅承托/更可靠姿态证据并冻结新的独立测试集；不能用本批已看过的holdout反复调参后再声称独立通过。

## 顺序采样与CSV

17段视频共解码3154帧，实际视频时长合计105.133秒；按每6帧取一帧，共529次实际模型推理。每段使用独立临时数据库，按 `frame_index / fps` 推进虚拟时钟，每秒记录一次，不循环、不延长片段，不制造真实历史。

109个采样点：54个 `ok`、32个 `pose_unknown`、20个 `no_person`、3个 `zone_unknown`；状态为站53、坐1、未知55。这里是采样计数，不是准确率。唯一接纳的坐姿位于 `adl-11` 第180帧，另行观察画面确认其坐在床沿；这属于事后诊断，未加入冻结清单充当新的独立成功样本。

完整顺序统计见 [sequence-summary.json](public-scenes/2026-12-03/sequence-summary.json) 和 [sequence-totals.json](public-scenes/2026-12-03/sequence-totals.json)。真实导出函数产出0行：每段从五分钟边界之后1秒开始，片长均未覆盖下个五分钟节点。此项验证没有凭空补齐CSV节点，**不证明五分钟持续采集或真实作息规则已验收**。导出是五分钟节点快照，并非五分钟多数投票或完整覆盖率统计。

## 设备故障与未完成项

本轮早先只读检查中，板端服务在线、相机/MQTT正常，约7.4FPS，采样错误计数0，但采样质量停在 `clock_jump`。当时独立核对的设备当前时钟与操作机相符，需按已合并恢复方案备份、迁移并经核时后恢复；不能直接抹掉隔离标记或旧历史。

随后直接6022连接关闭、经服务器转发返回Connection refused；服务器上6022已无监听。本机ICS以太网也为Disconnected/0bps，无192.168.137网段板端邻居。远程无法确认设备是否断电、网络是否移动，不能归因于应用崩溃。本轮没有部署恢复修复或更改设备配置，也未启动额外NPU模型。

仍需完成：设备链路恢复后的采样时钟修复部署与回归、同款OM回放、坐姿泛化修复，以及足时长真实历史驱动规则的验证。公开短片无法替代个人作息基线、床区/卫生间标定、App接收或报警验收。现场网络恢复后可继续自动采样和回放，无需用户重复表演动作。

## 复现与检查

需要本机Python、numpy、OpenCV和ONNX Runtime；不需要安装Ultralytics，不会自动下载模型或数据。素材和模型由调用者放在仓库外。输出目录必须是仓库外的新空目录，已有结果不会覆盖。

```powershell
python tools/public_scene_replay.py --model <模型绝对路径> --dataset-dir <素材目录> --output-dir <新输出目录> --manifest docs/public-scenes/2026-12-03/manifest.json
python tools/public_sequence_replay.py --model <模型绝对路径> --dataset-dir <素材目录> --output-dir <另一个新输出目录> --clips "adl-07-cam0.mp4,adl-08-cam0.mp4" --stride 6
```

验证：44项现有采样/恢复/发布/集成测试、7项单帧回放测试、3项顺序回放测试通过，共54项。新增测试覆盖拼接裁剪、坐标还原、标签不进入推理、禁止导入时副作用、多人/未开放状态拒绝、路径边界、按真实视频时长推进及五分钟节点不补齐。编译和diff检查通过。生产 `src/` 无改动；素材、图像、模型、真实配置及数据库均未加入版本控制。
