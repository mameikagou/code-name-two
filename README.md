# Zhihu Markdown crawler

这个项目用 `uv` 跑知乎爬虫，把指定知乎用户的 authored 内容保存成 Markdown。

默认目标：

```bash
https://www.zhihu.com/people/ban-ma-ban-ma-30-2
```

默认会抓三类内容：

- `answers`
- `articles`
- `pins`

推荐运行 Playwright 版本。它会打开一个独立 Chrome profile，第一次需要你在窗口里登录知乎，后续会复用这个会话：

```bash
uv run python scripts/zhihu_crawl_playwright.py \
  --out-dir data/zhihu/jingshui2008 \
  --user-data-dir .browser/zhihu \
  --sleep-min 0.8 \
  --sleep-max 2.2
```

直接 API 版本也保留着：

```bash
uv run python scripts/zhihu_crawl.py \
  --out-dir data/zhihu/jingshui2008 \
  --sleep-min 0.8 \
  --sleep-max 2.2
```

如果知乎返回 401、403、429、验证码或验证页，脚本会立即停止并保存断点。

## Cookie

知乎现在通常不允许未登录接口直接读取用户列表。优先用 Playwright 登录会话，不想开浏览器时也可以把你自己的知乎 Cookie 保存到本地文件，例如：

```bash
mkdir -p .cookies
$EDITOR .cookies/zhihu.txt
```

文件内容可以是完整的一行：

```text
Cookie: key=value; key2=value2
```

也可以只放：

```text
key=value; key2=value2
```

然后运行：

```bash
uv run python scripts/zhihu_crawl.py \
  --out-dir data/zhihu/jingshui2008 \
  --cookie-file .cookies/zhihu.txt \
  --sleep-min 0.8 \
  --sleep-max 2.2
```

不要提交 `.cookies/`。仓库已经在 `.gitignore` 里排除了它。

## 输出

输出目录默认是：

```bash
data/zhihu/jingshui2008
```

文件结构：

```text
data/zhihu/jingshui2008/
  answers/
  articles/
  pins/
  index.md
  manifest.jsonl
  .crawl-state.json
```

- 每条内容保存为一个 Markdown 文件
- `index.md` 是总索引
- `manifest.jsonl` 是机器可读清单
- `.crawl-state.json` 是断点文件，重复运行会继续爬

## 提速参数

每页最多 20 条，这是脚本默认值：

```bash
--limit 20
```

想更快可以降低页间延迟：

```bash
--sleep-min 0.3 --sleep-max 1.0
```

不建议设置成 0。脚本不会做验证码绕过、代理池、反检测伪装；一旦知乎要求登录、验证或限流，会直接停下来保存现场。

## Playwright 登录态

Playwright 在本机当前环境能跑，登录态保存在：

```text
.browser/zhihu
```

不要提交 `.browser/`，里面是本地浏览器 profile。
