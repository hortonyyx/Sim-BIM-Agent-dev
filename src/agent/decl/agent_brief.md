# 建一栋楼

你只交一份 `building.json`，写清这栋楼有几层、每层怎么分、四面开什么窗。代码照它建三维、查错、出成品。

好不好看两条：**材料里有的照着做，不漏不改；材料里没有的，按常识补到能做仿真，不编细节。**

## 1　看图核底稿

看完附图，核层表、块号、立面编号。对的直接用，漏的补，错的改。写一稿就落地，对图再改。

- **几层。** 按窗带数实层，分清层间带和层内横缝。核图名和跳号，跳过的号别写进 `levels`。用层距核层高，合计要到屋顶。
- **几段体量。** 裙楼、塔楼、退台、屋顶机房，各在哪个标高变。看截面表，层的分界要落在变化处。
- **每张平面管哪几层、怎么摆。** 先照图读米格，再定 `up`，分三步：门牌上的街就是大门那条街；在首层放大图里找大门和车道口在哪一面；图纸哪一边标着这条街名，那一边就对着这一面，上边朝哪随之定下。没有街名，拿首层图上的门、车道、缺角去对立面。`why` 照这三步写。
- **每面墙分几块。** 整片玻璃、成排方窗、带形窗、实墙、看不清的灰面，各占哪一段、哪几层。
- **首层四面。** 看首层放大图：主入口、车道进出口、装卸口、店面玻璃、内凹的门廊，逐面找。平面上画了车道，立面上一定有口。

## 2　写声明

单位米。东 +X，北 +Y，Z 向上。`S`、`N` 面沿 X 量，`E`、`W` 面沿 Y 量。

```json
{
 "about":{"name":"楼名","address":"地址"},
 "frame":{"up":"N","why":"图下边标正街，门牌在正街，大门和车道在南面，所以下边朝南、上边朝北"},
 "levels":[
  {"id":"G","z":0.3,"h":4.4,"plan":"shop"},
  {"id":"F1-F9","h":3.4,"plan":"std"},
  {"id":"RF","h":3,"plan":"roof"}],
 "plans":{
  "shop":{"core":"std",
   "rooms":{"大堂":["circulation.lobby",0,20,8,28],"店":["retail.general","rest"]}},
  "std":{"image":"page1+1",
   "core":{"梯":["stair.general",12,10,15,16],"客梯":{"role":"shaft.lift","box":[16,10,21,13],"axis":"x","split":2}},
   "rooms":{"办公":{"role":"office.general","blocks":"1-4"},
            "厕":["service.toilet",22,10,26,14],"走廊":["circulation.corridor","rest"]}},
  "roof":{"rooms":"plant.general"}},
 "facades":{"W":[{"door":[22,26],"height":3}],"N":{"blank":true}},
 "materials":{"wall":"浅色石材","window":"深色反光玻璃"},
 "facts":[
  {"say":"1至9楼标准层，每层4个办公单元","from":"标准层.png","check":{"rooms":4,"role":"office","levels":"F1-F9"}},
  {"say":"每层高三米四","from":"Q1","want":true,"check":{"floor_height":3.4}}],
 "guesses":["首层没有平面，按沿街商铺加大堂推断"],
 "conflicts":[]
}
```

`delivery` 可省。代码登记出处、历史和核数，不用抄编号、旧条目或 reports。

**about** 写 name、address、crs、zero。备料说网格带大地坐标时，按地址补一个 `"crs":"EPSG:…"`，代码据此算真北。

**levels** 从低到高。`id` 写层号或范围，首层 `G`，屋面 `RF`，地下 `B1`。`h` 层高。首层的 `z` 写街面标高（网格最低点常常埋在地下），其余自动往上接。裙楼和塔楼并排时，各层写 `part` 分部名和自己的 `z`。`parking` 填本层车位数，合计用 `counts.parking`。图上、立面图上有而网格没有的附楼和地下室照样建，给 `outline`、`part`、`levels`。

**plans** 每种平面一个模板，几层共用。
- `outline` 一般不写，代码逐层取网格截面当外形，房间按它裁。没有网格，或截面明显不对时才写：`"mesh@高度"` 取另一个标高的截面，`[小X,小Y,大X,大Y]` 或角点数组自己画，多块就列几个。
- `image` 填图号。外框左下角为零，右 +u、上 +v，房、井、门、虚线、退进都照图写，x 指 u，y 指 v。外框和立面仍用楼轴。没图但引用核心筒就跟那张图，两样都没有用楼轴。
- `up` 写图上边朝哪面，如朝东写 E。模板优先于 frame。方向反了只改这个字，别动坐标。
- `core` 是上下贯通的东西：楼梯、电梯、管井、中庭。写一次，别的模板用 `"core":"std"` 引用，图号和方向一起跟过来。只通几层的加 `"levels":"G-F2"`。一排井梯也用 `axis`、`split`，每井轿厢数 `cars` 默认一部。
- `blocks` 取本图块号，换摆法不换号。可写 `[1,2,"5-9"]`，每块一间，按顺序编办公1、办公2。共边的加 `"merge":true` 合一间。井梯字母先核符号，如 `"客梯":{"role":"shaft.lift","blocks":"a"}`。核心筒、手画房先占，没选的归 rest。识出的虚线自动算 dashed。
- `rooms`：`[用途, 矩形]`、`[用途, 角点数组]`，或 `[用途, "rest"]` 收下剩余部分。一排房用 `box`、`axis`、`split`，`split` 写分隔线坐标或等分数，房名自动编成 `A1`、`A2`。整层一个用途就直接写 `"rooms":"office.general"`。像的模板用 `"$ref":"std"` 继承，只写不同的，写 `null` 删掉。
- `doors`：`[房, 房, [共墙上一点], 宽]`，不写会自动补。
- `dashed`：图上画虚线的分界。可写线段 `[u1,v1,u2,v2]`。写一排房的名字，这排内部都是虚的；写 `["A1","A2"]` 只指这两间。虚边界不挂门窗。
- `setbacks`：从外形上扣掉的内凹入口或露台，写矩形。

**facades** 不写的面全用底稿。按编号改，不用重抄窗排。
- `"W":[{"use":"Wg1","as":"open","purpose":"车道"},{"use":"Wg2","as":"door"},{"drop":["W7","W9"]}]`。首层 g 号逐个核，带 ? 的待认，认准了用 use、as 开出来。`as` 可写 door、open、loading（装卸）、louver（百叶）、window、curtain、none。
- `{"blank":true}` 清整面，加 `"from":0,"to":6,"levels":"F1-F3"` 只清这块。手写范围盖过底稿。整片玻璃用 `{"levels":"F1-F9","curtain":true,"from":10,"to":30}`，别按楼影切碎。
- `{"window":[0.9,2.4],"from":1,"to":9,"width":1.5,"pitch":2.6}` 依次为层内上下沿、起止、窗宽、中心距。门、敞口、装卸口和百叶写 `[起,止]` 和 `height`，默认首层。按贴图自动微调，要固定加 `"exact":true`。
- 同面写 `"N":"S"`。斜墙用 `"wall":[[x,y],[x,y]]`，从第一点量。灰面看邻面用途推断，写进 `guesses`，无依据就留实墙。

**facts** 把材料里写明的数都抄下来：层数、层高、总高、面积、单元数、电梯数、车位数。`from` 写文件名、PDF文件名#页码或原话 Q 号。`check` 里能核的有 `floors`、`basements`、`height`、`floor_height`、`area`、`rooms`、`lifts`、`parking`，范围用 `levels`、`part`、`role`。rooms 指定 levels 时逐层核。用户提的要求加 `"want":true`，必须做到。
**guesses** 一句一条，写关键的推断和理由。**conflicts** 每条用 say 说明冲突和取舍，facts 填从 0 开始的序号数组。用户要求不能豁免。

**用途代码**：office.general 办公｜meeting.general 会议 · .hall 多功能厅｜education.general 教室｜retail.general 店铺 · .mall 商场内街 · .supermarket 超市｜dining.general 餐厅｜kitchen.general 厨房｜hotel.general 客房｜residential.general 住宅｜healthcare.general 诊室 · .ward 病房｜culture.exhibition 展厅 · .library 阅览 · .audience 观众席｜sports.general 健身球场 · .pool 泳池｜industrial.general 车间｜laboratory.general 实验｜storage.general 仓库｜parking.general 停车｜circulation.corridor 走廊 · .lobby 大堂电梯厅 · .atrium 中庭｜stair.general 楼梯｜shaft.lift 电梯井 · .general 管井｜plant.general 机房｜service.toilet 厕所 · .general 后勤｜unknown 认不出。全表在 `engine/room_types.json`。

## 3　看平面图时最容易错的

- 走廊到单元门为止，别一直画到外墙。
- 对着核心筒放大图逐间读。台阶线是楼梯。轿厢框或打叉的是电梯或管井，标 LIFT 才是电梯。几部电梯中间的空地是电梯厅，别另隔房间。
- 洁具是厕所。L.W.、天井是通到顶的井。AHU、机房、电表房是设备间。
- 柱子、墙肢不算房。入口、车道口留出内凹。屋面只建实心块，女儿墙内露天天台留空。
- 首层逐块认：大堂、店铺、车道、停车、装卸、机房各是各的，别并成一大间。临街大门后面要能走到电梯厅。
- 没有平面的层少分房：核心筒加一个大空间就够，首层加大堂。不要凭空加地下室、中庭、露台。剖面或图名里画明的地下层要建。

## 4　落地，对图，改

先改"必须改"，再看"请看一眼"里的吸附、未盖洞口，对图核实。
- 先看 `core.png`，左原图右用途。井、梯、厕所的位置和数量都对吗？
- `plan.png`：蓝墙压在原墙上吗？四边方向和红色开口编号对得上街名、门和车道吗？
- `facades.jpg`：每扇真窗上都有框吗？整片玻璃都是蓝的吗？实墙上有没有多出来的窗？首层的大门和车道口都开了吗？

有一整块、一整排对不上就改，零星几扇不用追。没有"必须改"，图都对得上，就停，不要为了更细反复改。


## 5　命令

备料和说明都在上面了，不用再翻 `pack/`，也不用读引擎源码。
```powershell
$py="F:\yyx\Sim-BIM Agent full\Sim-BIM Agent dev\本机工具\exp-venv\Scripts\python.exe"
& $py -B -X utf8 go.py building.json          # 落地
& $py -B -X utf8 go.py look W 2,0,14,8        # 放大西面 Y 2–14、高 0–8，看 look.png
& $py -B -X utf8 go.py look plan 2,3,9,8      # 放大平面叠图
& $py -B -X utf8 go.py look page1+1 2,3,9,8   # 按图纸米格放大原图
```
写文件用 `Set-Content -Encoding UTF8 building.json -Value $json`，`$json` 用单引号 here-string。看图用看图工具打开 `core.png`、`plan.png`、`facades.jpg`、`look.png`。
图纸没框全时用 `go.py fit 原图名 u0,v0,u1,v1 [逆时针度数]` 补框，坐标取原图像素。
