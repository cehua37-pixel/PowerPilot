# 文件夹工程只读映射

依据 [工程说明](../templates/eprj3-intro.md)、[真实索引](../templates/sample_test/sample_test.eprj3)、[P1 源文件](../templates/sample_test/sch/Schematic1_1/P1.esch2) 和 [4.1.128 内置格式文档](eda_cli_probe.md)。

## 从索引定位页面

`read_eprj3("templates/sample_test")` 读取同名 `sample_test.eprj3`，也可直接传索引路径。索引为 UTF-8 JSON，`format` 为 `folder`。按 `profile.sheets` 中的页 UUID 遍历，使用页对象的 `schematic_uuid` 查 `profile.schematics`，取其 `name` 和页的 `title` 构造 `sch/<name>/<title>.esch2`。样例得到 `sch/Schematic1_1/P1.esch2`。顶层 `default_sheet` 在这里不是图页 UUID。

目录名与工程名可以不同。读取目录时优先找同名索引，否则只接受唯一的根索引。复制与整工程校验要求根目录恰好有一个 `.eprj3`。缺键、对象类型错误和失效的原理图引用会产生带索引路径的 `ValueError`。文件不存在仍抛出 `FileNotFoundError`。

| 样例相对路径 | 内容与校验方式 |
| --- | --- |
| `sample_test.eprj3` | 顶层工程名、版本标识与 `profile` 索引。本地解析 JSON 并检查图页路径 |
| `sch/Schematic1_1/Schematic1_1.ecfg` | 原理图配置记录流 |
| `sch/Schematic1_1/P1.esch2` | 图页和嵌入库文档的记录流 |
| `pcb/PCB1.epcb2` | PCB 记录流 |
| `panel/Panel1.epan2` | 面板记录流 |

对后四类文件递归逐个执行 `format validate --file`。复制整个工程目录时，其他文件和空目录也保留。以相对 POSIX 路径为键，对所有文件计算 SHA-256。先检查副本与原件一致，若要改名，只重命名副本根索引并更新顶层 `name`。校验后再次核对原件，新增或缺少文件也视为不一致。

## 从行记录提取器件

1. `iter_records(path)` 按顺序返回行号、JSON 头和正文。每行以 `||` 分隔头和正文，记录尾为 `|`，末行可省略尾符。`头部JSON|||` 与末行 `头部JSON||` 都表示空正文，返回 `None`。解析器按文档内的类型和头部 `id` 顺序更新，同一标识的空正文移除旧记录。
2. 每个 `DOCHEAD` 开始新文档。本文件含 26 个文档段，只提取 `docType=SCH_PAGE` 且 `uuid` 匹配索引页的段，排除 SYMBOL、FOOTPRINT、DEVICE 和 BLOB 等库数据。
3. 依据 `TMSchComponent` 和 `TSchAttr`，将 `ATTR.parentId` 关联到页内 `COMPONENT` 的头部 `id`。`partId` 指向符号部件，不能用作器件实例键。按 `key` 和 `value` 组成属性字典，过滤无有效 `Designator` 的图框和网络标识，不把导线属性当成器件参数。

## 导线、符号和网络标识

- **导线**。样例图页有 11 个 `WIRE` 组和 23 条 `LINE`。每条线段以 `lineGroup` 指向同文档的组头 `id`，端点为 `(startX, startY)`、`(endX, endY)`。还要核对组类型，`LINE` 也可以属于 `BUS`。网名取 `ATTR(parentId=wire_id, key="NET")` 的 `value`，如 `SW` 和 `VOUT`。同组线段相连，跨组几何连接要求至少一条线段的端点落在另一条线段上，涵盖端点重合和 T 接。两条线段仅在内部十字交叉时不相连。
- **符号与引脚**。图页 `COMPONENT` 的 `Symbol` 属性关联 `DOCHEAD.docType="SYMBOL"` 的文档 UUID，按 `partId` 选择部件及对应 `PIN`。引脚的 `Pin Number`、`Pin Name`、`Pin Type` 属性通过 `parentId` 指向符号文档内的引脚行。图页没有逐实例复制这些引脚。引脚号和功能不明时必须保留歧义，不能根据绘图方位推定 D/G/S。
- **坐标**。本地记录使用 `yAxisDirection="up"`。令引脚连接点的局部坐标为 `(u, v)`。若实例 `isMirror=true`，先把 `u` 取反。再按实例 `rotation` 逆时针旋转，最后加实例位置 `(x, y)`。以旋转 90° 为例，结果为 `(x - v, y + u)`，其中 `u` 已处理镜像。不要额外翻转 Y 轴或把引脚自身的朝向叠加到实例旋转中。
- **网络标识和端口**。无有效 `Designator` 的实例需进一步检查符号文档的 `META.docType`。本机 `TMSymbol` 定义 18 为 NETFLAG，19 为 NETPORT，20 为图纸符号。18/19 的网名读图页实例的 `ATTR(key="Name")`。样例中 5 个 18 类实例的位号为 null，分别是 SW、VOUT、LOAD_EN 和两处 GND。19 来自内置文档，样例未出现。兼容其他文件时还需识别独立的 `NETLABEL` / `PORT` 记录。

以上是记录解释和后续连通分析的约束。`read_eprj3` 仍只返回有位号的器件。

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

所有属性保留原始字符串或 null。结果另含 `schematic`、`sheet` 和 `component_id`。禁止篡改内部 `id`、`uuid`、`ticket`、`g_ticket`、`parentId`、`partId`、`lineGroup` 等关联标识。当前解析器只读。后续仅在完整副本上通过官方接口修改候选字段，再做格式校验、参数回读、网络差异和同工况复验。
