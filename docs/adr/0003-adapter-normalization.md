# ADR-0003 数据源适配器归一化

- 状态：已采纳（Accepted）
- 日期：2026-08-12

## 背景
演示用模拟器，生产接真实企业系统。排产内核不应感知数据来源差异。

## 决策
定义 `AggregatedContext` 统一契约与 `ErpAdapter/WmsAdapter/MesAdapter` 协议（`app/adapters/base.py`）。`simulator` 与 `rest` 两种实现，经 `DATA_SOURCE` 切换，排产内核只消费归一化上下文。

## 结果
- 正向：模拟器与真实系统无缝切换；新增数据源只需实现协议，不动内核。
- 负向：真实系统需适配到标准契约（read 归一化、write 回调），对中台不标准接口有改造成本。

## 备选
- 内核直接调企业 SDK：耦合重、无法演示——否决。
