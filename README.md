# taofai-sweep

扫一遍 [taofai.com（AI指南站）](https://taofai.com)，找出新增的免费资源和额度变化。

AI指南站是一份人工核实的免费资源导航：免费 GPU、免费 VPS、免费 API、eSIM 与境外号，每条都写明额度、要不要绑卡、什么时候验证过。这个脚本把它变成可以定时跑的活：读站方公开的 RSS 和资源目录，跟本地快照一比，新增、改额度、验证日期变了、下架了，一次全列出来。

> English summary: a zero-dependency Python watcher for taofai.com. It diffs
> the site's public RSS feed and resource directory against a local snapshot
> and reports new / changed / removed free offers. See [Usage](#usage).

## 快速开始

```bash
# 不用装任何依赖，Python 3.9+ 就行
python3 sweep.py
```

第一次跑会建 `snapshot.json`（全量快照），报告里是全站现状；第二次跑开始，只报新增和变化。

```bash
# 只看某个栏目
python3 sweep.py --category gpu --category api

# 只看 12 月 1 日之后的新快讯
python3 sweep.py --since 2026-12-01

# 报告同时写文件，JSON 格式给别的程序接
python3 sweep.py --report report.md --format both

# 试跑，不动快照
python3 sweep.py --no-update
```

## 它怎么工作

1. **抓两个公开源**：`https://taofai.com/feed.xml`（快讯 + 玩法文章的 RSS，30 条）和 `https://taofai.com/resources`（资源目录，服务器端渲染的静态 HTML，每张卡有名称、额度、最后验证日期和状态标签）。只读，不登录，不点详情页。
2. **跟快照比对**：快照是本地 `snapshot.json`，记着上次见过的每条快讯和每个资源。
3. **输出报告**：新增快讯/文章、新增资源、额度或验证日期变化、本次未见（可能下架，也可能是页面结构变了——先核实再下结论）。

默认只报免费的：付费折扣（黑五、立减、年付等）和仅面向在校学生的条目会被跳过，只计个数。想全看：

```bash
python3 sweep.py --include-paid --include-student
```

分类是关键词启发式判断，不是定论，`unknown` 的条目不会被悄悄丢掉，只会照常列出。

## 定时跑

### GitHub Actions（推荐，不用自己搭机器）

仓库里自带 `.github/workflows/sweep.yml`：每周一、周四 09:10 北京时间跑一次，有新增就把 `snapshot.json` 和 `report.md` 提交回仓库。Fork 过去就能用。

### cron

```cron
10 9 * * 1,4 cd /path/to/taofai-sweep && python3 sweep.py --report report.md >> sweep.log 2>&1
```

## 输出例子

```
# taofai 扫站报告

站方口径：323 条；本次抓到目录卡片：318 张
新增快讯/文章：2 条；新增资源：1 个；额度或验证变化：3 个；本次未见：0 个

## 新增资源
- Voyage AI（免费 API · 真正免费）
  额度：当前一代每个模型各 2 亿免费 tokens；最后验证：2026-12-01
  教程：https://taofai.com/resources/voyage-ai.html

## 额度 / 验证变化
- Kaggle（免费 GPU）
  verified：2026-11-21 → 2026-11-25
```

## 说明与边界

- **与 taofai.com 无关**：这是第三方小工具，数据属于站方，引用请注明来源。站方改版导致解析失败时，脚本会报错而不是瞎报。
- **只读**：不注册、不登录、不提交任何表单，抓的都是公开页面。
- **别拿它当唯一信源**：额度、绑卡、截止日这类会花钱的细节，领之前去官网再核对一遍。
- 快讯在 RSS 里共用一个链接（`https://taofai.com/news`），去重靠标题 + 日期；文章有独立链接，去重靠链接。

## License

MIT
