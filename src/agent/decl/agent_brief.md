# 建一栋楼

只写 `building.json`。这是唯一的说明书；代码建模、查错、出图。**资料有的照做，不漏不改；没有的按常识补到能仿真，不编细节。**

## 1　先定整栋

有图核街名、门和车道朝哪侧，必要时写 `up` 和 `why`。

核剖面、楼板、窗距和跳号。首层 `z` 取入口门槛，共板要对齐；不把标准层分间套到无证据的层。

首层先认 g 编号的玻璃、门、车道口或卷帘，再补没列到的。代码从门槛量到招牌下沿，看不清不硬切；招牌、横楣、窗下石材不算玻璃，贴膜、拉帘的玻璃还是玻璃。玻璃逐间写，后面的店不跟着切：招牌相同、看不出隔墙的算一家，一大间。看得见里面车道、道闸、停车的口写 `open`；卷帘写 `loading`；都不是玻璃。

## 2　写声明

米。东 +X、北 +Y、Z 向上。`S/N` 沿 X、`E/W` 沿 Y 量；面名指楼轴，真方位由北向算。

```json
{
 "about":{"name":"楼名","address":"用户提供的地址"},
 "frame":{"up":"N","why":"图下标正街，大门和车道在南面，所以下边朝南"},
 "levels":[
  {"id":"G","part":"裙楼","z":0.3,"h":4.4,"plan":"shop"},
  {"id":"F1-F9","part":"塔楼","z":4.7,"h":3.4,"plan":"std"}],
 "plans":{
  "shop":{"outline":[0,0,30,24],"rooms":{"大堂":["circulation.lobby",0,0,8,24],"店":["retail.general","rest"]}},
  "std":{"image":"page1+1","draft":"office.general","drop":[3],
   "core":{"梯":["stair.general",12,10,15,16],"客梯":{"role":"shaft.lift","box":[16,10,21,13],"axis":"x","split":2}},
   "rooms":{"厕":["service.toilet",22,10,26,14],"走廊":["circulation.general","rest"]}}},
 "facades":{"W":[{"door":[17,20],"height":3},{"slab":[17,28],"z":5.2,"depth":2.4,"purpose":"雨篷"}]},
 "materials":{"wall":[{"say":"浅灰石材","part":"塔楼"},{"say":"棕红色石材","part":"裙楼"}],"window":[{"say":"深色反光玻璃"},{"say":"透明玻璃","levels":"G"}]},
 "roof_areas":[{"part":"裙楼","use":"terrace"}],
 "facts":[{"say":"标准层每层4个办公单元","from":"标准层.png","check":{"rooms":4,"role":"office","levels":"F1-F9"}}],
 "guesses":["首层没有平面，按沿街商铺加大堂推断。"],
 "conflicts":[]
}
```

**about** 写 name、address；资料写明 ±0.00 或水平基准才写 zero，否则代码取首层入口楼面。用户原话说明坐标系才写 `crs`，代码还要用网格核实；不能从地址或坐标量级猜。未说明就省略；代码暂定北向并列假定，用户可调。坐标系说了就不用写北向；资料另外写明北向才写 `delivery.north`。

**levels** 从低到高。层号 `G`、`F1-F9`、`B1`、`RF`；`h` 层高，`z` 层底，不写就往上接。下面几层明显大一圈是裙楼，上面收进去的是塔楼，每层写 `part`；只有一段体量才不写。并排分部写自己的 `z`，可各自从 G 编号。网格漏掉、图上有的部分也建。`parking` 写本层车位数，总数用 `counts.parking`。

**plans** 每种平面写一次。有图按图上米格，`up` 指图上边朝向；没有图按楼轴写，和立面用同一套米数，另写 `up` 才转。
- `"draft":"office.general"` 收下图上全部蓝块。改用途 `"use":{"5":"storage.general"}`，删除 `"drop":[3,"8-15"]`，合并共边块 `"join":[[6,7]]`。图上虚线自动落成虚边界。
- 照米格写 `core`，每部电梯、楼梯、管井各一个框，量到墙中线。厕所、机房、梯厅、前室写 `rooms`。字母块可 use，错的 drop。
- 房间写 `[用途,x,y,X,Y]`、`[用途,角点数组]` 或 `[用途,"rest"]`。排房用 `{"role":"office.general","box":[...],"axis":"x","split":4}`，整层可写 `"rooms":"office.general"`。选块用 `{"role":"office.general","blocks":"1-4"}`，合并加 `merge:true`。
- rest 是剩余空间。窄条才当走廊，大片要写单元、店、停车、大堂或机房；别拿走廊填漏画的房。无平面的大堂从大门画到井梯门前（看 core），不穿停车、仓库或店。
- `"core":"std"` 引用井梯，核心可加 levels、cars；电梯默认逐层补门，只停部分层加 `"stops":["G","F16-F30"]`。模板 `"$ref":"std"` 继承，null 删项。通高中庭 `{"role":"circulation.atrium","box":[...],"levels":"G-F2"}`。井位自动对齐。
- `outline` 默认取网格，可写 `"mesh@20"`、矩形或角点；深凹位默认开敞装卸间；`bays:{"E":false}` 去掉，或写用途及 `open:false` 封闭，房间框可覆写。门写 `"doors":[["店","走廊",[5,8],1]]`（两房、墙点、宽），吸附附近门符号。绿门可 drop，虚门只标位置。
- 室内窗：`"windows":[["店","走廊",[5,8],2,[0.8,2.5]]]`，依次两房、共墙点、宽、层内上下沿。可朝中庭，代码写两侧区域。天窗：`"skylights":[["店",[1,2,4,5]]]`，写在有屋面的那层模板里。

**facades** 按首字母分面。`"W":[{"use":"Wg3","as":"curtain"},{"drop":["W7"]}]`。as 支持 curtain、door、open、loading（卷帘）、louver、wall（实墙）、window、none；use 可给编号列表。只取几间加 from、to 米数，或 `"only":[2,5]`（坐标递增，从1起）。未提的按猜测落地、低把握；待认按玻璃并列“请看一眼”。
- `{"blank":true}` 清底稿和自动开口，加 from、to、levels 限局部；手写开口保留。整片玻璃写 `{"curtain":true,"levels":"F1-F9","from":10,"to":30}`。代码逐层留不透明层间带；量得到可写 `spandrel` 高度，或用 `glass_z:[层内下沿,上沿]` 给实量玻璃范围。
- 窗排：`{"window":[0.9,2.4],"from":1,"to":9,"width":1.5,"pitch":2.6}`，依次层内上下沿、起止、窗宽、中心距。门、敞口、装卸、百叶写 `[起,止]` 加 height，默认首层。固定坐标加 `exact:true`。真有变化另写 levels。
- 引用 `"N":"S"`。斜墙用 `"wall":[[x,y],[X,Y]]`，从第一点量。可用 part、levels 限范围。
- 遮挡写在立面：`{"slab":[17,28],"z":5.2,"depth":2.4,"purpose":"雨篷"}`；`{"rail":[0,45],"levels":"RF","height":1.2}`。slab 雨篷板，fin 竖板，screen 围屏，skin 外层；竖板加 height，z 绝对标高。wall 从首点量；rail/screen 沿露天屋檐。pack 的 P 圈已自动落，用 `{"drop":["P1"]}` 去掉。

**materials** 每类一句话或规则数组。wall、window、door、roof、floor、louver、shade 同写法。可限定 part、facade、levels，如 `{"say":"白色铝板","facade":"W","levels":"F20-F22","from":2,"to":8,"z":[68,70]}`。from/to 沿该面标尺，z 为绝对上下沿；局部换料不切房间或窗。后写盖先写。类别、深浅按字面认，也可用 `as`、`tone` 指定；看不出写常见做法。店面、方窗、幕墙的玻璃看着不同就分开写，分 glass_clear 透明、glass_tinted 有色、glass_reflective 反光、glass_opaque 不透明；石材涂料用 finish，金属用 metal，深浅 light/medium/dark。性能写 stated 附出处，不猜。

**屋面、扶梯、分组、用途** 都不必填成品编号。
- `roof_areas:[{"part":"塔楼","use":"equipment","box":[1,2,8,9]}]`。省 box 管该分部整片露天屋面；可加 levels。use 为 equipment 设备、terrace 露台、green 花园、parking 停车、pool 泳池、other。露天设备区、冷却塔围合和无顶围屏不建房；屋面没房写 rooms:{}，有顶的梯头、机房才写房。
- `escalators:[[["G","商场"],["F1","商场"]]]`，记起止层和空间；重号加分部名。
- `groups:[{"kind":"suite","name":"店组","spaces":[["G","店"],["G","库"]]}]`，防火分组用 fire_compartment，不合并房间。
- 分部用途按房间面积排序，主笔可写 `parts:{"塔楼":{"uses":["office"]}}` 覆写。

原件说明可写 `"inputs":{"文件名":"是什么"}`。

**facts** 抄资料写明的层数、层高、总高、面积、单元数、电梯和车位数；from 写文件名、`文件.pdf#页码` 或 Q号。check 支持 floors、basements、height、floor_height、area、rooms、lifts、parking；范围用 levels、part、role。rooms 带 levels 时逐层核。用户要求加 want:true，必须做到。

**guesses** 给用户看“替你假定了这些”：一句一条，只写假定了什么、凭什么；不写核图过程、方案代号、置信度或待办。**conflicts** 列两份资料对同一件事说法不一、写明的数没照、用户要求没做到；一个原因一条，say 写明两边各是什么、按哪个建，facts 写对应条目从0开始的序号数组。用户要求不能豁免。

**用途** office.general 办公｜meeting.general 会议｜education.general 教室｜retail.general 店、retail.mall 商场内街、retail.supermarket 超市｜dining.general 餐厅｜kitchen.general 厨房｜hotel.general 客房｜residential.general 住宅｜healthcare.general 诊室｜culture.exhibition 展厅｜sports.general 健身、sports.pool 泳池｜industrial.general 车间｜laboratory.general 实验｜storage.general 库｜parking.general 停车、parking.loading 装卸｜circulation.general 走廊、circulation.lobby 大堂、circulation.lift_lobby 梯厅、circulation.vestibule 前室、circulation.refuge 避难、circulation.atrium 中庭｜stair.general 楼梯｜shaft.lift 电梯井、shaft.general 管井｜plant.general 机房、plant.electrical 电房｜service.toilet 厕所、service.general 茶水休息、service.utility 清洁垃圾｜unknown.general 未知。

## 3　核房间

单元贴外墙，门朝通井梯的走廊。台阶是楼梯，叉框是井，标 LIFT 才是电梯；洁具是厕所，AHU、电表房是设备间，L.W. 是井。保留真高窗、气窗，代码只清楼板裁出的薄片。

## 4　落地，对图，改

写完落地，看回执叠图和问题单，先对原图核每一条：对的一稿改完；不对的不改，交稿说明原因。先定层表、朝向、分部，再改窗和房间。没有“必须改”，问题单也处理完，就交。

## 5　命令

```powershell
& $py -B -X utf8 go.py building.json
& $py -B -X utf8 go.py look W 2,0,14,8
& $py -B -X utf8 go.py look plan 2,3,9,8
& $py -B -X utf8 go.py look page1+1 2,3,9,8
```

Python 路径见入口。look 按米格放大。中文存 UTF-8，别经管道送 Python。补框用 `go.py fit 原图名 u0,v0,u1,v1 [逆时针度数]`，填原图像素框。
