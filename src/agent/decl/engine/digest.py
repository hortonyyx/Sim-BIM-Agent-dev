"""落地后给模型看的提示。引擎自己已处理好的流水账只进审计，剩下的写全，不叫模型去翻文件。"""
import re

# 从上到下按对成果的影响排。数字是一类最多写几条。
ASK=(
    ('平面按 .* 的坐标读了|轮廓外房间|余区窄块已并',4),
    ('疑似照抄|变成了问号',2),
    ('找不到模板|引用不存在|这一条没有用上|已去掉(立面项|门|窗) (?!.*洞口重叠)',4),
    ('建议改 up|更合，凹口|电梯排列方向不合|旋转180',2),
    ('分部待核',1),
    ('横梃',1),
    ('余区写成了走廊',2),
    ('像(楼梯|电梯)的',2),
    ('疑有未编号单元',2),
    ('核层高|跳号|请核层表|层数 |楼顶 |主屋面|图上写明|楼层图未',2),
    ('网格有实体',1),
    ('总高 ',1),
    ('漏接梯井|中庭只画一层',3),
    ('已去掉房间|已去掉核心筒|不共边|少了',3),
    ('对外门或开敞段|首层没有对外门',1),
    ('漏玻璃|整排窗|未盖洞口|未交代窗',3),
    ('无可用共墙通路|没有可通行共墙|不通井梯|不临可通井梯',3),
    ('框待核|外框残差|外框贴合度|贴合度',2),
    ('号块没用上|仍有大半并进|长宽乘',2),
    ('请核用途|没写用途',2),
    ('与截面差|外形 .*建议',2),
    ('图上疑有墙',1),
    ('车位|counts|units ',2),
    ('材料规则未命中',2),
)
# 这些是引擎做完的事，或者模型改不了的事。
DONE=re.compile('落在(斜墙|指定墙)|已裁至可用墙段|已按层高裁剪|已向 .* 补门|已在外墙补门|已扣 |归整层高|账目已补|分段贯通|已停止贯通|补贯通|同轴，已合并'
                '|重叠，已优先|已去掉宽不足|已去掉 \\d+ 个离开主体|截面收边|截面已收去|灰面无贴图底稿|仅取最大块|没有门、洞口|模型墙少图线|按贴图吸附|已避让|井梯零头'
                '|暂列 unknown|街面候选|切过.*建议标高|按截面定位|整体平移|推断对外门|屋面不另建层')

def shorten(s,n):
    s=re.sub(r'，?（?共 \d+ [段处]，?[^，。；]*result\.json[^，。；）]*）?','',' '.join(s.splitlines()))
    return s if len(s)<=n else s[:n-1]+'…'

def digest(messages,limit=8):
    groups=[[] for _ in ASK]
    other=[]
    for m in dict.fromkeys(messages):
        if DONE.search(m):continue
        k=next((i for i,(p,_) in enumerate(ASK) if re.search(p,m)),None)
        (other if k is None else groups[k]).append(m)
    lines=[]
    for (_,most),items in zip(ASK,groups):
        if not items:continue
        text='；'.join(shorten(m,300 if '{' in m else 170) for m in items[:most])
        if len(items)>most:text+=f'；另有 {len(items)-most} 处同类'
        lines.append(text)
    lines.extend(shorten(m,140) for m in other[:2])
    # 装不下的说一声，不悄悄丢。
    if len(lines)>limit:lines[limit-1:]=[f'另有 {len(lines)-limit+1} 类较小的没列，改完上面的再看']
    return lines
