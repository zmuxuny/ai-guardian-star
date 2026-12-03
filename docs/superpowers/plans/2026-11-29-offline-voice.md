# 板端离线语音试聊 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox syntax for tracking.

**Goal:** 板端麦克风输入普通话，离线识别、Qwen回答、本地合成并从原耳机口播出，有限时段试聊。

**Architecture:** 独立Python进程复用回环WebSocket音频，监听/思考/播报轮流执行。独立ASR/TTS环境与现有Qwen运行时留仓库外；生产检测不改代码或依赖。

**Tech Stack:** Python3.10、sherpa-onnx、numpy、websocket-client、既有llama-server。

**Spec:** docs/superpowers/specs/2026-11-29-offline-voice-design.md，用户本轮“开始”批准。

## Global Constraints

- 所有识别、模型请求及合成都在板端；不保存真实音频或转写，不公开模型/备份。
- 输入最长15秒，模型30秒/48 token（低于原96上限），低优先级双线程模型，ASR单线程、TTS双线程且nice10，播放48kHz单声道S16、20ms帧。
- 连续3次一秒采样FPS低于基线70%或可用内存低于2GiB，终止自有试聊；所有子进程和连接可清理。
- 不自动合并、不启用常驻，不改变v5、报警规则、检测服务或生产Python环境。

## Review Focus

- 非对齐PCM/重采样不能破坏播放格式：任务1格式边界测试。
- 输出音频回灌及网络排队旧帧不能触发下一轮：任务2静音期排空测试。
- 对讲并发必须阻止试聊；连接数不可判定也拒绝：任务2排他检查测试。
- 模型故障不能追加假回答或保留半轮历史：任务1失败历史测试。
- 挂死模型/ASR/TTS、断连和信号必须有硬截止：任务2进程截止与清理测试。

## Task 1: 可测试的离线对话核心

**Files:** Create `src/offline_voice_core.py`; Test `tests/test_offline_voice.py`。
**Interfaces:** `pcm_frames(samples, rate) -> list[bytes]`产生1920字节帧；`Conversation.respond(text) -> str`维护有限历史，调用注入的模型；`SpeechGate.feed(pcm) -> bytes | None`按语音/静音切句，最大15秒；`ResourceGuard.update(fps, available) -> bool`。

- [x] 写失败测试：PCM长度/采样率/无效输入；静音不触发/断句/15秒上限；失败不污染历史/上下文裁剪/结束词；资源连续跌落与恢复。
- [x] `python -m unittest tests.test_offline_voice -v`确认缺模块失败。
- [x] 实现纯逻辑，避免导入硬件与可选语音库。
- [x] 同命令确认通过，提交核心与测试。

## Task 2: 音频与模型运行入口

**Files:** Create `tools/offline_voice_chat.py`, `tools/offline_voice_board.py`; Extend `tests/test_offline_voice.py`。
**Interfaces:** CLI `python -m tools.offline_voice_chat --config PATH --seconds 180`；配置仅本机路径/回环URL；board工具提供prepare/check/start/stop，隔离会话与PID所有权。

- [x] 写失败测试：非回环地址拒绝、其他对讲连接/未知检查拒绝、过期输入清空、超时子进程清理、自有PID验证、损坏帧拒绝。
- [x] 运行测试确认新增失败后，实现麦克风后台接收/有界缓存/处理时丢弃，ASR/模型/TTS均有进程硬截止，合成按原通路节奏播放。
- [x] 使用已有资产清单核对Qwen，固定语音依赖/模型版本/许可/哈希；先私有备份生产指纹和SQLite快照，再准备新环境。
- [x] board检查原WebSocket连接数、进程/资源/音频状态；无法确认排他时拒绝，必要变更单列。
- [x] 运行相关回归/编译并独立全分支审查，修复阻断；提交并push至现有PR #41，再上传逐项哈希核对。

## Task 3: 板端语音实测与交付

**Files:** Create `docs/local-llm/offline-voice-2026-11-29.md`; Update own协作记录与计划。

- [x] 独立环境样例ASR/TTS、自有Qwen短句、音频输送检查；记录匿名时延、版本、资产哈希、检测FPS及内存。
- [x] 用合成提示语播放后请用户确认耳机/音箱听到；再开启有截止时间的真人三轮试聊。只记录匿名计数/时延，不记录原话。
- [x] 报告实际达成项及未验证项，停止自有进程/监听端口；复验原检测PID/重启次数/相机/FPS/生产指纹。
- [x] 相关测试与diff检查，更新PR #41和协作记录，不自行合并。

## 执行记录

- work_state_read/write当前工具未暴露；临时状态位于忽略目录`.tmp/offline-voice-work-state.json`，本计划和分支提交保留可审阅进展。
- 用户已批准离线方案及开始实施；允许隔离资产下载与试聊，生产补丁若必要仍单独说明。

- 最终执行：2026-12-03，源码4014942；32本机/板端测试及独立审查通过；3条有效真人输入为2次模型问答+1次语音退出，用户确认上下文正常。最终TTS/模型均成功、清理核验通过。失败轮与速度/空识别限制保留在最终报告，不表示3次模型问答或常驻/物理断网通过。
- Ruling：实际33字TTS约24.7秒、66字触发30秒截止，故最终限制32字并提示20字/48 token；TTS尝试2线程且低优先级。不同回复不能作同句加速对照，最终仍有等待和2次空识别。
