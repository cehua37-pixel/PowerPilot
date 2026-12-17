# 文件夹工程只读映射

依据 [工程说明](../templates/eprj3-intro.md)、[真实索引](../templates/sample_test/sample_test.eprj3)、[P1 源文件](../templates/sample_test/sch/Schematic1_1/P1.esch2) 和 [4.1.128 内置格式文档](eda_cli_probe.md)。

## 从索引定位页面

`read_eprj3("templates/sample_test")` 读取同名 `sample_test.eprj3`，也可直接传索引路径。索引为 UTF-8 JSON，`format` 为 `folder`。按 `profile.sheets` 中的页 UUID 遍历，使用页对象的 `schematic_uuid` 查 `profile.schematics`，取其 `name` 和页的 `title` 构造 `sch/<name>/<title>.esch2`。样例得到 `sch/Schematic1_1/P1.esch2`。顶层 `default_sheet` 在这里不是图页 UUID。

## 从行记录提取器件

1. 每行以 `||` 分隔 JSON 头和正文，记录尾为 `|`，本例最后一行无尾分隔符。样例中也存在 `头部JSON|||` 空正文记录。解析器按文档内的类型和头部 `id` 顺序更新，同一标识的空正文移除旧记录。
2. 每个 `DOCHEAD` 开始新文档。本文件含 26 个文档段，只提取 `docType=SCH_PAGE` 且 `uuid` 匹配索引页的段，排除 SYMBOL、FOOTPRINT、DEVICE 和 BLOB 等库数据。
3. 依据 `TMSchComponent` 和 `TSchAttr`，将 `ATTR.parentId` 关联到页内 `COMPONENT` 的头部 `id`。`partId` 指向符号部件，不能用作器件实例键。按 `key` 和 `value` 组成属性字典，过滤无有效 `Designator` 的图框和网络标识，不把导线属性当成器件参数。

## 字段与修改边界

| 安全读取的来源 | Pydantic 字段或示例 | 阶段 4 约束 |
| --- | --- | --- |
| `Designator` | `designator`，如 L1、Q1 | 用于定位和回读，调参时保留 |
| `Value` | `value`，L1 为 10uH，C1 为 22uF，Q1、J1 缺失时为 None | 标称值候选，需核对实际料号与模型是否一致 |
| `Supplier` 为 LCSC 时的 `Supplier Part` | `lcsc`，L1 为 C168076，Q1 为 C700953 | 选型标识，换料应经器件接口核准，不能只改编号 |
| `Supplier Footprint` | `footprint`，Q1 为 SOT-23。本例 `Footprint` 原值为 null | 供应商封装描述不等同于内部封装引用 |
| `Manufacturer Part`、`Name` | 保留在 `attributes`，如 AO3400A、`={Value}` | 不将名称表达式冒充数值 |
| `DC Resistance(DCR)`、`RDS(on)` | L1 为 62mΩ，Q1 为 27mΩ@4.5V | 原文含单位和测试条件。仅已确认的自定义仿真参数可作为修改候选，不能伪改厂商规格 |
| ESR | C1 无此属性，保留缺失 | 不补零或猜测键名，先核实模型来源 |

所有属性保留原始字符串或 null。结果另含 `schematic`、`sheet` 和 `component_id`。禁止篡改内部 `id`、`uuid`、`ticket`、`g_ticket` 及 `parentId` 等关联标识。当前解析器只读。后续仅在完整副本上通过官方接口修改候选字段，再做格式校验、参数回读、网络差异和同工况复验。
