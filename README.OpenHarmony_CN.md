# OpenHarmony 适配说明

> 本文件为 `zmuxuny/ai-guardian-star` 在 OpenHarmony / HarmonyOS 平台上的适配说明。

## 项目概览

| 项目 | 说明 |
| --- | --- |
| 上游仓库 | https://github.com/zmuxuny/ai-guardian-star |
| 项目简介 | AI 守护星（AI Guardian Star）是一款基于华为昇腾 Atlas 边缘计算平台与鸿蒙 OS 生态的智能老人看护系统。通过轻量化 AI 算法实时分析摄像头画面，精准识别老人摔倒、久坐、危险区域入侵等异常行为，并通过鸿蒙原生应用秒级推送告警信息至监护人，为独居老人提供全天候、非接触式的安全监护。系统融合昇腾 CANN 硬件加速能力与鸿蒙分布式特性，兼顾识别精度、响应速度与隐私保护，致力于用 “昇腾 + 鸿蒙” 技术栈解决居家养老的核心痛点。 |
| 主要语言 | Python |
| 默认分支 | `main` |
| 当前许可证 | Apache-2.0 |
| 关键词 | — |

## API 使用

- 本适配版保持与上游 `zmuxuny/ai-guardian-star` 一致的公共 API，对外接口签名未做改动。
- 技术栈：Python；主要模块目录：`entry`、`src`。
- 接口、参数与返回值说明以源码模块的导出声明及构建配置（`oh-package.json5`、`hvigorfile.ts`、`build-profile.json5`）为准。

## 示例代码

- 示例入口：仓库内示例目录与单元测试用例，可直接参考调用方式。
- 典型调用顺序：引入依赖 → 初始化实例或参数 → 调用目标接口 → 处理返回值与异常回调。

```text
// 以仓库实际导出为准，示意调用顺序
init(config) -> api.call(request) -> handle(result | error)
```

## 兼容性说明

| 项目 | 说明 |
| --- | --- |
| 适配平台 | OpenHarmony / HarmonyOS |
| 集成方式 | 源码集成（Python） |
| 构建配置 | `oh-package.json5`、`hvigorfile.ts`、`build-profile.json5` |
| 已验证能力 | 核心接口编译通过、基础调用链路可用 |
| 已知限制 | 仅在上述平台完成验证；其他平台的可用性以构建配置中的约束为准 |

## 开源协议

本适配版按 **Apache License 2.0** 协议开源；上游原始许可为 Apache-2.0，如两者存在冲突，以上游原始许可为准。
