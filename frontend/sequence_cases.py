"""Authored public examples. Keep spellings and expected answers out of runtime code."""

# Prefix, prefix pinyin, word, correct code, actual keys, suffix, suffix pinyin.
SLIPS = [
    ("你在","nizai","学习","xuexi","xueix","什么","shenme"),
    ("我的","wode","输入法","shurufa","shuruaf","坏了","huaile"),
    ("我想换一台","woxianghuanyitai","电机","dianji","dianij","",""),
    ("请用","qingyong","鼠标","shubiao","shubio","点击","dianji"),
    ("你有","niyou","时间","shijian","shijain","吗","ma"),
    ("我还没收到","wohaimeishoudao","邮件","youjian","youjain","",""),
    ("请把","qingba","文件","wenjian","wenjan","发给我","fageiwo"),
    ("我在","wozai","公司","gongsi","gonsi","楼下","louxia"),
    ("我们明天","womenmingtian","开会","kaihui","kaiuhi","",""),
    ("今天","jintian","天气","tianqi","tianqii","真好","zhenhao"),
    ("刚才","gangcai","网络","wangluo","wangluoo","断了","duanle"),
    ("我在","wozai","学校","xuexiao","xuexaio","门口","menkou"),
]

SHORT = [
    ("我们今天讨论","产品需求文档","cpxqwd"),
    ("我已经在整理","会议待办事项","hydbsx"),
    ("服务器提示","网络连接超时","wlljcs"),
    ("我已经申请","售后退款","shtk"),
    ("麻烦把","快递放门口","kdfmk"),
    ("现在开始","期末考试复习","qmksfx"),
    ("飞控出现","传感器故障","cgqgz"),
    ("测一下相机的","图像采集频率","txcjpl"),
    ("软件升级之后","数据库连接失败","sjkljsb"),
    ("请确认","项目交付时间","xmjfsj"),
]

# Additional positions, near keys, omissions, duplication, longer sentences.
OTHER_SLIPS = [
    ("","", "周末","zhoumo","zhuomo","去看电影","qukandianying"),
    ("下午","xiawu","三点","sandian","sandain","出发","chufa"),
    ("请打开","qingdakai","浏览器","liulanqi","liuanqi","",""),
    ("这家","zhejia","餐厅","canting","cantiing","味道不错","weidaobucuo"),
    ("我刚收到","wogangshoudao","消息","xiaoxi","xioaxi","",""),
    ("帮我检查一下","bangwojianchayixia","代码","daima","daims","",""),
    ("请确认一下","qingquerenyixia","地址","dizhi","dizgi","对不对","duibudui"),
    ("快递放在","kuaidifangzai","门口","menkou","menkpu","",""),
    ("明天记得带","mingtianjidedai","手机","shouji","shoujji","充电器","chongdianqi"),
    ("我准备坐","wozhunbeizuo","火车","huoche","huoce","回家","huijia"),
    ("记得把","jideba","电脑","diannao","dianano","关掉","guandiao"),
    ("请把这份","qingbazhefen","报告","baogao","baogo","发给老师","fageilaoshi"),
]

OTHER_SHORT = [
    ("请更新","项目进度报告","xmjdbg"),
    ("先检查","网络连接状态","wlljzt"),
    ("可以试试","语音识别系统","yysbxt"),
    ("我在学习","计算机网络","jsjwl"),
    ("请安排","期末考试时间","qmkssj"),
    ("我们需要优化","数据库查询","sjkcx"),
    ("点击查看","物流配送信息","wlpsxx"),
    ("我想咨询","售后服务中心","shfwzx"),
    ("团队需要","数据分析工具","sjfxgj"),
    ("请给我","会议记录模板","hyjlmb"),
]


# Mixed native coverage, including four existing public vocabulary entries.
DAILY_SHORT = [
    ("帮我查一下", "快递单号", "kddh"),
    ("你家有多余的", "手机充电器", "sjcdq"),
    ("找不到", "空调遥控器", "ktykq"),
    ("学校发了新的", "课程安排", "kcap"),
    ("公司楼下的", "停车场入口", "tccrk"),
    ("我想看看", "地铁换乘路线", "dthclx"),
    ("请核对", "收货地址", "shdz"),
    ("明天的", "面试通知", "mstz"),
    ("帮我发一下", "会议邀请链接", "hyyqlj"),
    ("麻烦提供", "付款凭证", "fkpz"),
    ("需要修改", "项目启动时间", "xmqdsj"),
    ("我没有收到", "密码重置邮件", "mmczyj"),
    ("如何更改", "默认浏览器", "mrllq"),
    ("请打开", "系统设置", "xtsz"),
    ("建议更新", "显卡驱动", "xkqd"),
    ("我正在检查", "软件版本号", "rjbbh"),
    ("我们这边的", "网络连接异常", "wlljyc"),
    ("这台机器提示", "硬盘空间不足", "ypkjbz"),
    ("运行时出现", "内存访问错误", "ncfwcw"),
    ("无人机需要", "飞行控制系统", "fxkzxt"),
    ("请把这份", "数据分析报告", "sjfxbg"),
    ("记得准备", "考试复习资料", "ksfxzl"),
    ("我想申请", "售后维修", "shwx"),
    ("请帮我取消", "自动续费", "zdxf"),
]


def suites():
    """Pair each single slip with a correct control. No personal history."""
    for label, samples in (("原组", SLIPS), ("扩展", OTHER_SLIPS)):
        for corrected in (False, True):
            yield label + ("正确整句" if corrected else "错拼整句"), [
                ("", left + (code if corrected else typed) + right, pre + word + suffix)
                for pre, left, word, code, typed, suffix, right in samples]
    for label, samples in (("原组简拼", SHORT), ("扩展简拼", OTHER_SHORT),
                           ("综合简拼", DAILY_SHORT)):
        yield label, [(pre, key, word) for pre, word, key in samples]


def stress(bundle):
    """Generate paired long inputs from the existing authored dialogue cases.

    The unpunctuated sentences also test Rime segmentation. A missed full
    sentence therefore need not be a failure to recognize the intended edit.
    """
    import random
    import re
    import sqlite3
    from frontend.composition_cases import PAIRS
    from frontend.evaluate import suites as dialogue_suites
    from frontend.lexicon import SOURCE
    from personalization.edits import NEAR, pattern
    from service.correction import Spelling

    db = sqlite3.connect((bundle/"completion.db").as_uri()+"?mode=ro", uri=True)
    try:
        spelling = Spelling(db)
    finally:
        db.close()
    readings = {}
    with (SOURCE/"base.dict.yaml").open() as stream:
        for line in stream:
            fields = line.rstrip().split("\t")
            if len(fields) == 3 and fields[2].isdigit():
                word, sounds, n = fields
                if int(n) > readings.get(word, (0, ""))[0]:
                    readings[word] = int(n), sounds.replace(" ", "")

    def pinyin(text):
        out = []
        while text:
            for width in range(min(6,len(text)), 1, -1):
                if text[:width] in readings:
                    out.append(readings[text[:width]][1])
                    text = text[width:]
                    break
            else:
                if not spelling.sounds.get(text[0]):
                    return ""
                out.append(spelling.sounds[text[0]][0])
                text = text[1:]
        return "".join(out)

    rng = random.Random(403660)

    def slip(code, mode):
        if not mode:
            at = rng.choice([i for i in range(len(code)-1) if code[i] != code[i+1]])
            return code[:at]+code[at:at+2][::-1]+code[at+2:]
        at = rng.randrange(1, len(code)-1)
        if mode == 1:
            return code[:at]+code[at+1:]
        if mode == 2:
            return code[:at]+code[at]+code[at:]
        return code[:at]+rng.choice(NEAR[code[at]])+code[at+1:]

    clean, edited = [], []
    pairs = [(pre, key, word) for key, a, x, b, y in PAIRS for pre, word in ((a,x),(b,y))]
    for label, rows in [*dialogue_suites(), ("paired",pairs)]:
        if label not in ("dialogue", "fresh", "paired"):
            continue
        for index, (pre, code, word) in enumerate(rows):
            head = "".join(re.findall("[一-鿿]+", pre))
            left = pinyin(head)
            if (len(head) < 2 or len(code) < 5 or len(left+code) > 64 or
                    not spelling.reading(head+word, left+code, mixed=False)):
                continue
            typo = slip(code, index%4)
            assert pattern(typo, code)
            clean.append(("", left+code, head+word))
            edited.append(("", left+typo, head+word))
    yield "对话长句全拼", clean
    yield "对话长句错拼", edited
