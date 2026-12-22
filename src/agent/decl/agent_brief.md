# 建一栋楼

工作夹里没有别的说明文件，看完就写。只交 `building.json`，代码建模、查错、出图。

好不好看两条：**材料里有的照着做，不漏不改；材料里没有的，按常识补到能做仿真，不编细节。**

## 1　看图核底稿

看完附图，核层表、块号、立面编号。对的直接用，漏的补，错的改。写一稿就落地，对图再改。

- **几层。** 看小剖面，按窗带数层，核跳号。层高先用图注，再看窗距，同模板等高，余量归首层、裙楼或屋面。
- **几段体量。** 按截面分裙楼、塔楼和退台。夹层只画有楼板处，空处按下层通高。
- **每张平面管哪几层、怎么摆。** 几张图先按井梯对成同一个方向，再定 `up`，分三步：门牌上的街就是大门那条街；在首层放大图里找大门和车道口在哪一面；图纸哪一边标着这条街名，那一边就对着这一面，上边朝哪随之定下。没有街名，拿首层图上的门、车道、缺角去对立面。`why` 照这三步写。
- **逐墙核窗。** 分清幕墙、横窗、窗下墙和柱。贴邻纯灰留实墙，棚网树影看邻排或平面推断。
- **首层四面。** 放大核主入口、车道、装卸口、卷闸、内凹门廊和逐店外门。车道对照平面。店铺、大堂落地玻璃内会推断外门。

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
  "std":{"image":"page1+1","draft":"office.general","use":{"5":"service.toilet"},"drop":[3]},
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

**levels** 从低到高。`id` 写层号或范围，首层 `G`，屋面 `RF`，地下 `B1`。`h` 层高。首层的 `z` 写街面标高（网格最低点常常埋在地下），其余自动往上接。裙楼和塔楼并排时，各层写 `part` 分部名和自己的 `z`。`parking` 填本层车位数，合计用 `counts.parking`。图有、网格缺的附楼和地下室也建，写 `outline`、`part`、`levels`。

**plans** 先核图框，逐排数单元，核字和井梯。每种平面写一次，只改差别。
- 一行用整图 `"std":{"image":"page1+1","up":"E","draft":"industrial.general"}`。单元用 draft，别的按建议，井梯进 core。相邻的走廊、楼梯段、厕所隔间自动并成一间，走廊和大堂之间图上没墙就敞开。? 的块只认 15㎡ 以上的，小的不写，代码按位置补。各层图纸的井位差一两米会自动对齐，不用手挪。蓝块是单元，红虚线自动算虚边。`1单230/13` 是块 1，单元 230㎡，房号 13。按块号改。
- 换用途 `"use":{"5":"service.toilet","a":"shaft.lift"}`，删错块 `"drop":[3,"8-15","b-f"]`，合共边块 `"join":[[6,7]]` 取首号用途。切开 `"split":{"16":{"axis":"x","at":[12.4]}}`。自动房名 B5，切后 B16_1、B16_2。
- `up` 是图上边朝向，模板优先，方向反了只改它。图框左下为零，右 x 上 y，转向不改坐标。没图随引用的核心筒，否则用楼轴。
- 漏房用 `"rooms":{"厕":["service.toilet",2,3,6,7],"余":["circulation.general","rest"]}`。余下的一大片要写明是什么：标准层多是走廊，首层看是店铺、停车还是机房。手画优先，可写角点数组。一排写 role、box、axis、split（坐标数组或等分数）。整层可写 `"rooms":"office.general"`。只选几块仍可写 `"办公":{"role":"office.general","blocks":"1-4"}`，合并加 merge:true。
- `core` 同样写房，井梯可加 levels、cars。别层用 `"core":"std"`，沿用它的井梯。通高厅写 `{"role":"circulation.atrium","box":[0,0,6,8],"levels":"G-F2"}`。模板用 `"$ref":"std"` 继承，null 删项。
- `outline` 默认取网格，可写 mesh@高度、楼轴矩形或角点。setbacks 扣入口。doors 写 [房,房,[共墙点],宽]，省略自动补。dashed 写房名对或线段。

**facades** 默认用底稿。展开图 x 号按首字母分面，照常 use、drop。
- `"W":[{"use":"Wg1","as":"open","purpose":"车道"},{"use":"Wg2","as":"door"},{"drop":["W7","W9"]}]`。首层 g 号逐个核，带 ? 的待认，认准了用 use、as 开出来。`as` 可写 door、open、loading（装卸）、louver（百叶）、window、curtain、none。
- `{"blank":true}` 清整面，加 `"from":0,"to":6,"levels":"F1-F3"` 只清这块。手写范围盖过底稿。整片玻璃用 `{"levels":"F1-F9","curtain":true,"from":10,"to":30}`，别按楼影切碎。
- `{"window":[0.9,2.4],"from":1,"to":9,"width":1.5,"pitch":2.6}` 依次为层内上下沿、起止、窗宽、中心距。门、敞口、装卸口和百叶写 `[起,止]` 和 `height`，默认首层。按贴图自动微调，要固定加 `"exact":true`。
- 同面写 `"N":"S"`。斜墙用 `"wall":[[x,y],[x,y]]`，从第一点量。推断写进 `guesses`。

**facts** 把材料里写明的数都抄下来：层数、层高、总高、面积、单元数、电梯数、车位数。`from` 写文件名、PDF文件名#页码或原话 Q 号。`check` 里能核的有 `floors`、`basements`、`height`、`floor_height`、`area`、`rooms`、`lifts`、`parking`，范围用 `levels`、`part`、`role`。rooms 指定 levels 时逐层核。用户提的要求加 `"want":true`，必须做到。
**guesses** 一句一条，写关键的推断和理由。**conflicts** 每条用 say 说明冲突和取舍，facts 填从 0 开始的序号数组。用户要求不能豁免。

**用途代码** office.general 办公｜office.duty 值班管理处｜meeting.general 会议·.hall 多功能厅｜education.general 教室｜retail.general 店铺·.mall 商场内街·.supermarket 超市｜dining.general 餐厅｜kitchen.general 厨房｜hotel.general 客房｜residential.general 住宅｜healthcare.general 诊室·.ward 病房｜culture.exhibition 展厅·.library 阅览·.audience 观众席｜sports.general 健身球场·.pool 泳池｜industrial.general 车间｜laboratory.general 实验｜storage.general 仓库｜parking.general 停车｜parking.loading 装卸｜circulation.general 走廊·.lobby 大堂｜circulation.lift_lobby 电梯厅｜circulation.vestibule 前室｜circulation.refuge 避难层·.atrium 中庭｜stair.general 楼梯｜shaft.lift 电梯井·.general 管井｜plant.general 机房｜plant.electrical 电房｜service.toilet 厕所｜service.general 休息室、茶水间｜service.utility 清洁间、垃圾房｜unknown.general 未知。详见`engine/room_types.json`。

## 3　核平面

- 单元贴外墙，门朝通井梯的走廊。走廊到单元门为止，核未用块号。
- 放大核心筒。台阶是楼梯，叉框是井，标 LIFT 才是电梯，梯间空地是电梯厅。
- 洁具是厕所。L.W.、天井是通到顶的井。AHU、机房、电表房是设备间。
- 柱子、墙肢、家具、尺寸线不算房。入口、车道口留内凹。屋顶露台、四面围屏无顶的设备区不建房。
- 首层分大堂、店铺、车道、停车、装卸、机房。临街大门要通电梯厅。
- 无平面只分核心筒、大空间，首层加大堂。地下室、中庭、露台有图才建，别漏剖面地下层。

## 4　落地，对图，改

先改"必须改"，再看"请看一眼"里的吸附、未盖洞口，对图核实。
- 先看 `core.png`，左原图右用途。井、梯、厕所的位置和数量都对吗？
- `plan.png`：蓝墙压在原墙上吗？四边方向和红色开口编号对得上街名、门和车道吗？
- `facades.jpg`：每扇真窗上都有框吗？整片玻璃都是蓝的吗？实墙上有没有多出来的窗？首层的大门和车道口都开了吗？

有一整块、一整排对不上就改，零星几扇不用追。没有"必须改"，图都对得上，就停，不要为了更细反复改。


## 5　命令

备料见上文，无需翻 `pack/` 和源码。
```powershell
$py="F:\yyx\Sim-BIM Agent full\Sim-BIM Agent dev\本机工具\exp-venv\Scripts\python.exe"
& $py -B -X utf8 go.py building.json          # 落地
& $py -B -X utf8 go.py look W 2,0,14,8        # 放大西面 Y 2–14、高 0–8，看 look.png
& $py -B -X utf8 go.py look plan 2,3,9,8      # 放大平面叠图
& $py -B -X utf8 go.py look page1+1 2,3,9,8   # 按图纸米格放大原图
```
写文件用 `Set-Content -Encoding UTF8 building.json -Value $json`，`$json` 用单引号 here-string。只改几处就把小段 Python 同样存成 UTF-8 文件再运行，用管道送给 python 会把中文变成问号。看图用看图工具打开 `core.png`、`plan.png`、`facades.jpg`、`look.png`。
图纸没框全时用 `go.py fit 原图名 u0,v0,u1,v1 [逆时针度数]` 补框，坐标取原图像素。
