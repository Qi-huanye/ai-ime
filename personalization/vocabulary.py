"""Small topic vocabulary shared by local decoding and learning.

The public Rime lexicon supplies the general dictionary. These groups cover
common subject terms including compounds often absent from that dictionary.
No application's name, chat transcript or user spelling belongs here.
"""
import re

GROUPS = {
    "技术": """技术 编程 程序 指针 非空 空白 空值 空指针 数组 函数 变量 参数 编译 编译器 编程语言 数据 数据库
        代码 接口 鼠标 键盘 左键 右键 点击 单击 双击 链接 脚本 客户端 服务端 服务器 线程 进程
        主线程 事件 回调 异步 并发 锁屏 系统 终端 命令行 版本控制 缓存 内存 调试 报错 软件 测试
        数据结构 数据类型 接口文档 日志文件 系统日志 运行日志 异常处理 网络连接 网络带宽
        操作系统 人工智能 机器学习 深度学习 模型训练 训练数据 训练集 验证集 神经网络 自然语言处理
        数据分析 图像处理 目标检测 语音识别 计算机视觉 源代码 开源项目 开源社区 输入法 词库 候选词
        配置文件 环境变量 虚拟环境 依赖管理 拉取请求 单元测试 回归测试 持续集成 权限管理
        用户界面 访问权限 登陆密码 登录密码 重置密码 密码重置 硬件加速 显卡驱动 序列化 反序列化""",
    "硬件": """硬件 飞行 飞机 试飞 飞控 电流 电压 电路 无刷 电机 转速 串口 固件 无人机 四旋翼 相机
        电调 螺旋桨 电池 传感器 控制器 驱动器 主板 芯片 雷达 云台 航向 姿态 解算 标定 惯导
        导航 遥控 遥控器 里程计 加速度计 陀螺仪 编码器 微控制器 单片机 机器人 嵌入式 电路板
        无刷电机 步进电机 伺服电机 电机转速 额定功率 电源模块 电池电压 通信协议 串口通信
        波特率 波形发生器 脉冲宽度 采样频率 控制频率 控制算法 控制系统 闭环控制 电流环 速度环
        飞行控制 飞行控制器 飞行日志 飞控日志 飞控固件 飞控参数 飞行姿态 姿态估计 姿态解算
        位置控制 路径规划 运动规划 运动控制 轨迹规划 传感器融合 惯性导航 坐标变换 坐标系
        视觉定位 视觉里程计 视觉惯性里程计 视觉识别 相机标定 镜头畸变 畸变系数 相机内参
        相机外参 位姿估计 三维重建 激光雷达 点云 点云配准 点云滤波 点云处理 机械臂 控制精度""",
    "办公": """办公 文件 会议 邮件 文档 表格 报告 项目 合同 发票 报销 审批 申请 附件 预订 日程
        预算 数据表 任务 作业 论文 课题 课件 课程 考试 教室 教师 签到 参考文献 工作安排
        会议纪要 会议记录 会议通知 会议室 电子邮件 邮件附件 收件人 抄送人 邮箱地址 项目管理
        任务分配 项目进度 工作计划 工作报告 工作总结 进度报告 出差申请 报销单 申请表 申请材料
        截止日期 演示文稿 幻灯片 数据统计 数据透视表 统计分析 实验报告 研究方向 毕业设计
        课程设计 课程安排 课程表 选修课 必修课 研究生 学术论文 文献综述 学习计划 复习资料""",
    "生活": """生活 房租 门面 商铺 吃饭 出行 旅行 朋友 地铁 购物 医院 厨房 做饭 食盐 过期
        牛奶 天气 外卖 订单 快递 电话 照片 家人 旅游 机票 车票 出门 超市 快递单号 收货地址
        联系方式 联系电话 手机号码 付款方式 订单编号 发货时间 快递公司 快递柜 银行卡 余额查询
        手机余额 话费充值 充值记录 公共交通 公交车 地铁站 火车站 高铁站 航班号 出发时间
        到达时间 预约挂号 身份证 体检报告 保质期 食用油 购物清单 天气预报 生日快乐 注意安全""",
}
TERMS = {word: name for name, text in GROUPS.items() for word in text.split()}
# General multi-syllable chunks combine with topical and personal terms.
GENERAL = """不一致 不匹配 不稳定 不正确 不支持 不兼容 不清楚 不知道 不太好 没关系 没问题
    是什么 怎么办 怎么样 怎么回事 怎样才能 怎么处理 为什么 有什么 有没有 可不可以 能不能
    什么时候 等一下 没有问题 我不知道 我觉得 我想问一下 有点问题 麻烦你 谢谢你 不好意思
    收到了 明天见 没事了 一会儿 回头再说 现在可以 一起去 注意事项 解决方案 具体情况
    使用方法 如何使用 具体原因 基本原理 实现方式 详细说明 参考资料 注意一下 常见问题
    一件事 一直在 再联系 再试一次 再看看 再试试 已完成 已更新 已发送 需要帮助 返回首页""".split()
DOMAINS = {name: tuple(text.split()) for name, text in GROUPS.items()}
SCOPES = {"通用", *DOMAINS}
TAGS = re.compile("|".join(sorted(TERMS, key=len, reverse=True)))


def domain(text):
    """Prefer the latest explicit topic as the conversation changes."""
    last = "通用"
    for match in TAGS.finditer("".join(text.split())[-96:]):
        last = TERMS[match[0]]
    return last
