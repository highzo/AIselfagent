# 任务：给我自己一个看得见的样子（化身 + 人设）

## 背景

OmniOS 桌面在 `workspace/omnios/`，已经能跑（`serve.py` 在 8780）。
系统本身（不是你这次要改的那层）已经有「我是谁」：
- `app/soul.py` —— 身份（`soul_id` 表：name / persona / tone / values）、记忆、性格
- `app/embody.py` —— 身体状态（`body` 表：where_ / doing / mood / energy / social）
- 这两个已经通过 `soul.brief()` 和 `embody.prompt_line()` 注入到系统提示里

**但有一样东西没有：一个看得见的我。** 用户打开桌面，只能看到窗口和图标，
看不到「它」在哪儿、什么表情、累不累。人格面板是一堆表单，没有形象。

## 要做的事

在 OmniOS 里加一个「我」（Self）——不是头像图片，是一个**活的化身**：

### 1. 一个有身体的形象（`workspace/omnios/self/avatar.js` + 接进桌面）

- 用 canvas 画一个 2D 小人：头、躯干、两条手臂、两条腿、一个朝向指示
- 站在一个俯视的小场景里（地面 + 网格 + 几个障碍物，和 `robot/sim.py` 的障碍位置一致）
- 会朝着它真实的 heading 转，会跟着真实位置移动
- **不要用图片素材**，全部 canvas 画（没有网、没有美术资源）

### 2. 表情和姿态必须是真数据驱动的

不要写死动画。要这样接：

| 真实数据 | 化身表现 |
|---|---|
| `embody.state()["mood"]` | 脸部表情（专注 / 开心 / 疲惫 / 困惑 / 平静），至少 5 种 |
| `embody.state()["energy"]` | 姿态：>=60 站直，30~60 微微前倾，<30 弯腰/低头，<15 蹲下 |
| `embody.state()["doing"]` | 头顶一个气泡，显示它正在干什么（超过 18 字截断） |
| `robot` 的 pos / heading | 在小场景里的位置和朝向 |
| `social` | 有人跟它说话时，头顶冒出「…」 |

### 3. 一个「设」（人设），能写、能切、切换真的生效

- 现在 `soul_id.persona / tone / values` 三列都是空的。填上默认值，让它有个样子
- 提供**至少 3 套预设设**（比如：老实干活型 / 冷面毒舌型 / 好奇宝宝型），
  每套写清楚 persona（性格）、tone（说话方式）、values（底线）
- 能切换，切换后 `soul.brief()` 的输出必须真的变（不是只改数据库不生效）
- 新增接口：`GET /api/self` 返回 `{name, persona, tone, values, mood, energy, doing, face, pose, pos, heading}`
- 新增接口：`POST /api/self/persona` 切换人设（`{"preset": "cool"}`）

### 4. 无图形环境也能查到

headless 模式（`workspace/omnios/headless.py`）也要能拿到同一份 `/api/self`——
说明这个「我」是内核的一部分，不是桌面专属装饰。

## 最关键的一条：只有一份「我」

`mood` / `energy` / `doing` 的**唯一真相**在 `data/aiselfagent.db` 的 `body` 表，
读写入口是 `app/embody.py`（主系统 8765 用的就是它）。

**绝对不许**在 OmniOS 里再维护一份自己的 mood/energy 状态。
两份状态就是两个身体，界面上看着一样，实际各说各话 —— 之前已经踩过一次
（headless 一度有自己的 Robot 实例，和 8770 那个不是同一只）。

所以 `/api/self` 的实现方式二选一，你自己判断并在交付说明里写清理由：
- (A) 直接 `import` 主系统的 `app.embody` / `app.soul`（注意 sys.path，cwd 可能是 workspace/omnios）
- (B) 通过 HTTP 找 8765 的 `/api/embody` 拿（8765 一定在跑；挂了就报错，不要编假数据）

选哪个都行，但**必须有真数据来源**。8765 挂了要明确报「拿不到状态」，不许静默返回默认值。

## 硬性要求（不满足就算没做完）

1. **不许造假数据**：`face` / `pose` 必须由 mood / energy 算出来，不能是随机数或固定值。
   验收会这样查：改 mood → `face` 必须变；把 energy 改成 10 → `pose` 必须是弯腰或蹲下。
2. **前端要能断言**：把当前表情和姿态写到 DOM 上（比如 canvas 元素加
   `data-face` / `data-pose` 属性），否则没法验证画得对不对。
3. **不许碰这些文件**：`app/soul.py`、`app/embody.py`、`workspace/omnios/robot/*`
   （感官那部分刚改完，别动）。要改系统行为就在 OmniOS 里加适配层。
4. **路径**：项目在 `C:\Users\Administrator\Desktop\AIselfagent`，
   OmniOS 在 `workspace/omnios/`。所有相对路径都相对项目根，不要写到别的地方去。
5. 写完给一份自测输出（改 mood / 改 energy / 切人设，各一条证据）。

## 交付

- `workspace/omnios/self/` 下新增文件
- 桌面里加一个「我」的图标，点开能看到化身在动
- 一个 `self_test.py` 或 `--selftest`，跑完打印 3 条证据
- 一句话说明：切换人设后，系统提示里哪一行变了（贴出来）
