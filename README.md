# 项目经济账本 (Project Ledger)

一个基于 Flask 的内部项目收支管理系统，面向小型团队或合伙人，提供项目流水记账、中介费拆账、审批工作流、分红管理、凭证附件等核心功能。

## 功能特性

### 📊 仪表盘与报表
- 全局入账/出账统计、净额概览
- 项目回款进度可视化（进度条 + 百分比）
- 进行中/已终止项目分类展示
- 首页项目列表整行可点击进入项目，编辑项目统一放到项目详情页，不在首页重复展示逐项目操作菜单
- 未回款 Top10 图表
- 按日期范围筛选的流水报表 + 支出对方 Pie 图

### 📁 项目详情页
- **财务摘要卡片**：应收（含介绍费）、介绍费、未收到费用 → 收入、支出、收支差额、净利润
  - 每个指标独立圆角卡片，白色底 + 细边框，视觉清晰
  - 净利润公式：`收入 - 支出 - 未付介绍费`（已付的中介费支出不再重复扣）
  - 收支差额和净利润支持红绿颜色区分正负
- **项目人员**：非负责人的管理员自动隐藏，负责人固定显示，其他人员列表可滚动
- **终止/删除操作**：按钮整合到标题栏，紧挨"编辑项目"旁
- **操作记录**：蓝色渐变头部 + 可折叠，筛选标签（全部/项目/财政/其他），最多显示 10 条
- **进展日志**：始终可见，+ 新增 + 查看全部按钮，最多 10 条可滚动

### 💰 流水记账
- 收入/支出流水登记（金额精确到分）
- **审批工作流**：新增/修改/删除流水均需审核通过
  - 普通审批人数 N = 发起时项目内所有启用中的非 admin 成员（含发起人、含项目负责人）
  - 发起人不自动同意；全员点击「普通同意」达到 N/N 后自动生效
  - 项目负责人/管理员拥有独立的「负责人/管理员审核通过」入口，可立即完成审批
  - 负责人先普通同意后，只要流程未完成，管理审核入口仍保留；两类记录独立保存
  - admin 不计入 N；admin 发起的事项也需要再点一次管理员审核
- 支出对方可选「中介费」类别，自动计入中介费已付金额
- 每笔流水支持多个凭证附件
- 项目资金池：收入/支出可选公户或资金池；公户与资金池之间支持独立划转，不影响项目利润
- 所有支出强制经过负责人/管理员审批、财务打款、上传回单后闭环，不能直接标记已付款
- 隐藏项目关联仅内置 admin 可管理；父项目总应收动态汇总，子项目完全不知道父项目存在
- 流水分页查看 + 逐笔账户余额

### 💸 付款闭环（报销 / 打款）
- 新增支出时可勾选「走付款审批流程」：**申请 → 审批 → 财务打款 → 上传回单 → 闭环**
- 财务页 `/finance`：待打款（填实付金额/方式）、待补回单（上传银行回单）、待确认到账、最近闭环
- 财务权限默认给管理员，也可以在用户管理里给普通用户勾选「财务」
- 待打款/待补回单/待确认到账会进入待办页、登录弹窗和每晚 20:00 的短信提醒
- 一笔申请只记一笔流水，打款只把该笔置为已结算，不会重复记账；详见 [docs/payment-workflow.md](docs/payment-workflow.md)

### 🧮 中介费拆账
支持两种中介费用模式（允许中介费为 ¥0）：
- **百分比模式**：按合同金额比例计提
- **固定金额模式**：全额扣除固定介绍费（不分摊）

两种资金流向：
- **我方另付**：流水记客户全额，介绍费从我方净额扣除
- **中介先扣**：流水记我方净额（介绍费已由中介扣留）

### 🎨 界面设计
- Bootswatch Lux 主题 + 自定义卡片样式
- 圆角卡片 + 柔和阴影 + 细边框分隔
- 财务数字独立白色卡片展示
- 蓝色区域使用 slate 渐变配色 `#5b7fa5 → #4a6d8c`
- 项目信息卡浅灰底色，区别于操作区域
- 大屏左右两栏，小屏自适应纵向堆叠

### 💵 分红管理
- 项目完工待清算或提前终止后，基于最终利润进行分红
- **分红对象排除管理员**，仅限项目普通成员
- 表格化分红登记：姓名 → 金额 → 动态剩余
- **一键均分**：剩余分红自动等额分配（余数归最后一人）
- 双重校验：不超过现金结余 + 不超过分红池

### 🔄 项目生命周期
```
进行中 → 申请完工/管理员标记提前终止 → 已完工待清算
                                              ↓
                              尾款、支出、资金划转、分红
                                              ↓
                               管理员财务清算关闭 → 已清算关闭（只读）

已完工待清算或提前终止的项目可以申请恢复为进行中；已清算关闭为最终归档状态。
```

### 🔔 待办提醒（审批通知）
- 顶部导航常驻「待办」铃铛 + 未处理数量徽标（有待办时铃铛摆动）
- **登录后第一次打开页面自动弹窗**列出待处理申请，可直接点「普通同意」或管理审核
- 仪表盘顶部显示「你有 N 件申请待处理」提示条
- `/approvals` 待办页：上半部分是「待我处理」（普通同意或管理审核），下半部分是「我已处理、等待其他成员」
- 点击待办正文会直接跳到对应流水/追加应收/项目审批区域并高亮；结束日期待办会直接打开对应弹窗
- 覆盖全部需要审批的申请：新增/修改/删除流水、追加应收、项目终止/复活/删除、计划结束日期变更
- 任何账号发起后都从 `成员同意 0/N` 开始，提交即通过不再存在
- 页面显示审核状态（`审核中 · 尚未通过` / `审核已通过`）、普通同意进度，以及「已同意 / 待同意」的具体成员姓名；达到 `N/N` 时自动生效，或由负责人/管理员管理审核立即生效

> 负责人或管理员的管理审核可跳过剩余普通成员；项目负责人默认承担该项目的财务操作。

### 📱 手机号与短信提醒
- 手机号**可留空**：留空＝该用户不收任何短信（例如 admin、还没定号码的实习生），随时可在编辑页补录
- 用户管理支持按「启用/禁用」「已填/未填手机号」筛选，也能按用户名或手机号搜索
- **每天 20:00** 检查一次：只要名下有未处理的申请就发一条短信，一天最多一条
- 短信按人聚合；模板 `SMS_512571109`（星瞳账本-代办事宜提醒）：`${n1}`=未做条数、`${n2}`=已过去小时数
- 管理员「短信」页可溯源：按项目统计发了多少条、发给了谁、成功/失败明细
- 服务器上由 `pm-sms-alert.timer` 每 30 分钟检查一次，配置见 [docs/sms-alerts.md](docs/sms-alerts.md)
- **测试白名单**：环境变量 `ALIYUN_SMS_ALLOW_PHONES`（逗号分隔）非空时，自动提醒只发给这些号码，方便先拿一个人试；清空即全量放开

### 📝 日志撰写规则与提醒
- 项目详情页可设置「谁要在每周哪几天写日志」（周一~周日多选，全选＝每天），同一个人重复添加即改频率
- 只有管理员和项目负责人能维护规则；规则对象必须是该项目成员
- 当天该写而没写，**每晚 20:00** 发短信提醒（暂用待办模板，条数＝当天未写的日志数）
- **登录后弹窗**：和待审批申请一起列出「今天要写的日志」，可直接点「去写日志」；顶栏铃铛同时显示待办数与待写日志数，待办页也有对应区块
- 服务器上由 `pm-log-reminder.timer` 每天 20:00 触发

### 🗑 用户删除
- 「用户管理」里每个用户都有一键删除（二次确认）
- 删除时会清理其项目成员关系与审批记录，历史流水的「发起人」等字段置空保留
- 保护：不能删除当前登录账号、不能删除内置 `admin`、至少保留一个管理员

### 👥 权限体系
| 角色 | 权限 |
|---|---|
| **管理员** | 所有操作权限（增删改查、审批、用户管理） |
| **普通用户** | 仅查看所在项目、创建项目、发起审批申请 |

## 技术栈

| 层 | 技术 |
|---|---|
| **后端** | Python 3.12 + Flask 3.0 |
| **ORM** | SQLAlchemy + SQLite |
| **前端** | Jinja2 + Bootstrap 5 (Bootswatch Lux) + Chart.js |
| **认证** | Flask-Login + Werkzeug 密码哈希 |
| **部署** | Gunicorn + systemd (Ubuntu) + Nginx |
| **UI 增强** | Bootstrap Icons + Chart.js |

## 快速开始

### 环境要求
- Python 3.10+
- pip

### 安装与运行

```bash
# 克隆仓库
git clone https://github.com/wanghongfei833/project_management.git
cd project_management

# 创建虚拟环境（可选）
python -m venv .venv
source .venv/bin/activate  # Linux/Mac
# .venv\Scripts\Activate.ps1  # Windows

# 安装依赖
pip install -r requirements.txt

# 启动开发服务器
python run.py
```

浏览器打开 `http://127.0.0.1:5000`。

### 初始管理员账号

首次启动自动创建管理员账号：

| 字段 | 值 |
|---|---|
| 用户名 | `admin` |
| 密码 | `admin123!` |

> ⚠️ **生产环境务必修改默认密码！**

## 项目结构

```
project_management/
├── run.py                 # 开发启动入口
├── requirements.txt       # Python 依赖
├── README.md              # 本文件
├── .gitignore
├── ledger_app/            # Flask 应用核心
│   ├── __init__.py        # 应用工厂
│   ├── routes.py          # 所有 HTTP 路由
│   ├── models.py          # ORM 数据模型
│   ├── forms.py           # WTForms 表单
│   ├── project_finance.py # 财务计算引擎
│   ├── schema.py          # 数据库迁移
│   ├── seed.py            # 种子数据
│   ├── utils.py           # 工具函数
│   ├── upload_paths.py    # 附件路径管理
│   ├── extensions.py      # SQLAlchemy / LoginManager 实例
│   └── middleware.py      # 子路径部署中间件
├── templates/             # Jinja2 模板
│   ├── base.html          # 布局模板
│   ├── dashboard.html     # 仪表盘
│   ├── login.html         # 登录页
│   ├── project_detail.html# 项目详情
│   ├── project_form.html  # 项目表单
│   ├── project_dividend.html # 分红页面
│   ├── transaction_form.html  # 流水表单
│   ├── transaction_edit.html  # 流水修改
│   ├── transactions_list.html # 流水列表
│   ├── reports.html       # 报表
│   ├── users_list.html    # 用户管理
│   └── ...                # 其余页面
├── scripts/               # 运维脚本
│   ├── start_pm_server.sh
│   └── stop_pm_server.sh
└── uploads/               # 附件存储（不纳入版本控制）
```

## 财务计算公式

### 项目详情页字段

| 字段 | 公式 |
|---|---|
| **应收（含介绍费）** | 合同全额（含中介费） |
| **介绍费** | 合同约定的中介费总额 |
| **未收到费用** | 应收 - 已收 |
| **收入** | 已结算收入流水总额 |
| **支出** | 已结算支出流水总额 |
| **收支差额** | 收入 - 支出 |
| **净利润** | 收入 - 支出 - 未付介绍费 |
| **未付介绍费** | max(介绍费总额 - 中介费支出流水, 0) |

> 净利润不会重复扣除已作为"中介费"支出记录的金额。

## 配置项（环境变量）

| 变量 | 说明 | 默认值 |
|---|---|---|
| `SECRET_KEY` | Flask 密钥（生产务必设置强密钥） | `dev-secret-key-change-me` |
| `DATABASE_URL` | 数据库连接串 | `sqlite:///ledger.db` |
| `UPLOAD_FOLDER` | 附件上传目录 | `./uploads` |
| `URL_PREFIX` | 子路径部署前缀 | 空（如 `/PM`） |
| `ALIYUN_SMS_ACCESS_KEY_ID` | 阿里云短信 AccessKeyId（未设置则不发短信） | 空 |
| `ALIYUN_SMS_ACCESS_KEY_SECRET` | 阿里云短信 AccessKeySecret | 空 |
| `ALIYUN_SMS_SIGN_NAME` | 短信签名名称（控制台已审核通过） | 空 |
| `ALIYUN_SMS_TEMPLATE_CODE` | 短信模板 CODE | `SMS_512571109` |
| `ALIYUN_SMS_PARAM_COUNT` / `ALIYUN_SMS_PARAM_HOURS` | 模板变量名（n1/n2） | `n1` / `n2` |
| `ALIYUN_SMS_REGION` | 短信接口区域 | `cn-hangzhou` |

## 金额单位

- **界面展示**：元（保留两位小数）
- **内部存储**：分（`BigInteger`，避免浮点误差）
- 转换：`元 × 100 = 分`，`分 ÷ 100 = 元`

## 部署（生产环境）

> 连接服务器、更新代码、备份、排错的完整说明见 [docs/aliyun-ops.md](docs/aliyun-ops.md)。

### 阿里云服务器

| 项目 | 值 |
|---|---|
| IP | 39.108.114.245 |
| SSH 配置 | `ssh aliyun`（密钥已配置） |
| 部署路径 | `/root/project/PM/` |
| 服务名 | `private-pm.service` |
| 端口 | Nginx → 127.0.0.1:5002 |

### Nginx + Gunicorn + systemd

```ini
[Unit]
Description=Private PM (Flask via gunicorn, conda env TIE)
After=network.target

[Service]
User=root
Group=root
WorkingDirectory=/root/project/PM
Environment="URL_PREFIX=/PM"
Environment="SECRET_KEY=请换成随机强密钥"
Environment="DATABASE_URL=sqlite:////root/project/PM/instance/ledger.db"
Environment="UPLOAD_FOLDER=/root/project/PM/uploads"
Environment="PATH=/root/miniconda3/envs/TIE/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
ExecStart=/root/miniconda3/envs/TIE/bin/python -m gunicorn -w 2 -b 127.0.0.1:5002 run:app
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```

## 安全说明

- 所有 POST 请求受 CSRF 保护
- 附件访问基于项目成员权限校验
- 上传路径做路径穿越防护
- 登录密码使用 Werkzeug 安全哈希
- 金额以分为单位存储，无浮点精度问题

## License

MIT
