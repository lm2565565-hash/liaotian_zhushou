# 局域网聊天助手

同一个局域网里的桌面聊天小软件：聊天、私聊、传图片和文件，带 AI 小助手，还能把自己写的 HTML5 小游戏分享到房间里大家一起玩。

- 客户端和服务端都用 Python 写成同一个程序：**谁创建聊天室，谁的电脑就是服务器，谁就是管理员**。
- 管理员退出，聊天室就解散；聊天记录和分享过的游戏随之清空，只有账号和封禁名单保留在这台电脑上。
- 其他人打开程序就能自动发现附近的聊天室，点一下加入；搜不到时手动输入 IP 也行。

## 快速开始

### 用 exe（不需要装 Python）

已经生成了单文件程序：`dist/lanchat.exe`。把它复制到每台要聊天的 Windows 电脑上双击运行即可。

也可以从 GitHub Releases 下载最新版：[lanchat.exe（v1.0.0，Windows 64 位）](https://github.com/lm2565565-hash/liaotian_zhushou/releases/download/v1.0.0/lanchat.exe)。

- 单文件 exe 启动时会先解压到临时目录，第一次打开稍慢，属于正常现象。
- Windows 询问网络访问时，请勾选“专用网络”并允许，否则别人搜不到也连不上你的聊天室。
- 让某台电脑只当服务器、不开界面：
  ```bash
  dist\lanchat.exe --serve --admin 管理员名字 --password 密码 --port 8765
  ```
- 打包后的程序没有控制台窗口，`--serve` 模式的运行日志写在 `%USERPROFILE%\.lanchat\lanchat.log`。

需要重新打包时：

```bash
pip install -r requirements-dev.txt
python -m PyInstaller --clean --noconfirm lanchat.spec
```

产物是 `dist/lanchat.exe`（约 210MB）。

### 从源码运行

需要 Python 3.10 或更高版本。

```bash
pip install -r requirements.txt
python -m app
```

第一次运行时 Windows 会询问是否允许网络访问，请勾选“专用网络”并允许，否则别人搜不到也连不上你的聊天室。

每台要聊天的电脑都执行上面两步，然后：

1. 一个人填写用户名和密码，点 **创建聊天室**。第一次用的名字会自动注册。
2. 其他人填写自己的用户名和密码，在“加入附近的聊天室”里选中那个房间，点 **加入**。搜不到就在输入框里填开房电脑的 IP（默认端口 8765）。

让某台电脑长期当服务器、不开界面：

```bash
python -m app --serve --admin 管理员名字 --password 密码 --port 8765
```

## 功能一览

| 模块 | 内容 |
|---|---|
| 聊天 | 主聊天室、一对一私聊（管理员也看不到）、表情、@提及、发出后 2 分钟内可撤回 |
| 图片与文件 | 图片直接显示在消息里；任意文件点击保存到“下载/lanchat/聊天室名”；图片上限 5MB，文件上限 50MB |
| 账号 | 开放注册，第一次使用的名字自动注册；账号保存在开房电脑上 |
| 管理员 | 右键成员：踢出、踢出并封禁、禁言（5 分钟到 1 天）、解除禁言；系统公告；房间设置（允许可执行文件、查看和解封封禁名单） |
| AI 私人助手 | 用自己的 Key，在“AI 助手”标签页私聊 |
| AI 房间助手 | 由开房的人配置，默认叫“小A”；全房间在主聊天室里 `@小A 问题` 提问，单独的 `@小A` 不会触发 |
| 小游戏 | 分享 HTML 文件即可；开桌、入座、旁观、中途加入、AI 玩家、桌内聊天、房间积分榜 |
| 局域网发现 | UDP 广播自动发现，手动输入 IP 兜底 |

### 配置 AI

点主窗口右上角的 **设置 → AI 助手**，填三项：

| 项目 | 示例 |
|---|---|
| 接口地址 | `https://api.deepseek.com/v1` |
| API Key | 服务商给的 Key |
| 模型名 | `deepseek-chat` |

任何提供 OpenAI 兼容接口的服务都可以用（DeepSeek、通义千问、智谱、Kimi 等），本地 Ollama 也行。填完点“测试连接”。

- **私人助手**：只保存在你自己的设置里，别人用不到。
- **房间助手**：只有你创建聊天室时才生效，费用算你的。不想提供就把“启用房间助手”取消。
- **AI 玩家**：开桌的人添加 AI 座位后，由开桌的人的私人助手配置来驱动。

### 玩游戏

1. 点左侧 **游戏** 标签 → **分享游戏**，选一个 HTML 文件（示例在 `games_examples/`），填好人数等信息。
2. 选中游戏，点 **创建桌子**。在桌子窗口里等其他人入座或旁观，人够了点 **开始游戏**。
3. 游戏在各自的窗口里运行。开局的人的电脑负责判定，这个人退出，这一局就结束。
4. 对局结束后自动回到桌子大厅，结果计入 **积分榜**，可以再开一局。

规则细节：每个人同一时间只能坐在一张桌子里；游戏桌内的聊天只支持文字；管理员可以强制结束任何一张桌子、下架任何游戏。

## 写一个自己的游戏

一个游戏就是一个 HTML 文件，在页面里引用同目录的 `lan_game.js`（示例目录里有这个文件，直接用浏览器打开示例就能预览界面）。

对局由开局的人的页面（**主机**）说了算：主机保存状态、判定每一步是否合法，然后把状态 `broadcast` 给所有人；其他玩家的页面只负责显示状态和上报操作。旁观者会收到主机广播的每一条状态，所以想让旁观者看到画面，就用 `broadcast`，不要只 `sendTo`。

```html
<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><title>点一下加一分</title></head>
<body>
<h1 id="score">0</h1>
<p>谁都可以点，每点一下全体加一分</p>
<script src="lan_game.js"></script>
<script>
var score = 0;
function render() { document.getElementById('score').textContent = score; }

LanGame.onInit(function () {
  LanGame.onData(function (data, from) {
    // 主机收到玩家的操作，更新状态并广播给所有人
    if (LanGame.role === 'host' && data.type === 'tap') { score += 1; LanGame.broadcast({ type: 'state', score: score }); render(); }
    // 其他人的页面只负责显示主机发来的状态
    if (LanGame.role !== 'host' && from === 0 && data.type === 'state') { score = data.score; render(); }
  });
  if (LanGame.role === 'host') LanGame.broadcast({ type: 'state', score: score });
  render();
});

document.body.onclick = function () {
  if (LanGame.role === 'host') { score += 1; LanGame.broadcast({ type: 'state', score: score }); render(); }
  else if (LanGame.role === 'player') LanGame.sendHost({ type: 'tap' });
};
</script>
</body>
</html>
```

把这个文件存成 `tap.html`，分享到房间时把“最少人数”设为 1，就能立刻自己开桌试玩。

完整接口：

| 属性 / 方法 | 说明 |
|---|---|
| `LanGame.role` | `'host'`、`'player'` 或 `'spectator'` |
| `LanGame.seat` | 自己的座位号，主机是 0，旁观者是 `null` |
| `LanGame.players` | 按座位排列的名字数组，空位是 `null` |
| `LanGame.aiSeats`、`LanGame.isAI(seat)` | 哪些座位是 AI |
| `LanGame.nameOf(seat)`、`LanGame.occupiedSeats()` | 座位上的名字、当前坐了人的座位 |
| `LanGame.onInit(fn)` | 页面就绪后调用一次 |
| `LanGame.onData(fn)` | `fn(data, fromSeat)`，收到别的座位发来的数据 |
| `LanGame.on('player_join' \| 'player_leave' \| 'end', fn)` | 中途有人加入、有人离开、对局结束 |
| `LanGame.broadcast(data)` | 主机专用：发给所有玩家和旁观者 |
| `LanGame.sendTo(seats, data)` | 主机专用：只发给指定座位，用于给中途加入的玩家同步状态 |
| `LanGame.sendHost(data)` | 玩家专用：把自己的操作交给主机 |
| `LanGame.requestAI(system, user)` | 主机专用：返回 `Promise<string>`，请 AI 给出下一步 |
| `LanGame.finish({scores: {座位: 分数}, winners: [座位]})` | 主机专用：结束对局并计分 |

游戏运行在沙箱的浏览器组件里，不能读写硬盘，也不能跳转到外部网站，只能通过上面的接口和房间通信。

## 项目结构

```
app/
  __main__.py          程序入口（图形界面 / --serve）
  protocol.py          消息类型和公共常量
  accounts.py          账号存储（SQLite，密码加盐哈希）
  llm.py               OpenAI 兼容接口调用
  discovery.py         局域网 UDP 广播发现
  server.py            服务端：一个聊天室的全部逻辑
  server_runner.py     在后台线程里运行服务端（开房者使用）
  settings.py          本机设置（settings.json）
  client/
    net.py             WebSocket 网络层（后台线程 + Qt 信号）
    welcome.py         欢迎窗口：创建或加入
    main.py            聊天主窗口
    dialogs.py         设置、分享游戏、房间设置、积分榜
    table.py           游戏桌窗口和游戏视图
    uiutil.py          样式、线程切换、消息渲染
  resources/lan_game.js  游戏接口库
games_examples/        示例游戏：井字棋、数字炸弹、四子棋
tests/                 测试
```

数据保存在用户目录下的 `.lanchat/`（`settings.json`、`accounts.db`、收到的图片），可用环境变量 `LANCHAT_HOME` 改位置。

## 运行测试

```bash
pip install -r requirements-dev.txt
python -m unittest discover -s tests
python -m pyflakes app tests
```

## 已知限制

- 安装包比较大：PySide6 的浏览器组件本身就有 100MB 以上。
- 密码在局域网内是明文传输的（没有加密），只适合可信网络。
- 积分由开局的人的电脑上报，技术上可以伪造。
- 对局由开局的人判定，这个人掉线这一局就结束；这种模型不适合要求精确同步的快节奏动作游戏。
- 目前只在 Windows 上验证过。
