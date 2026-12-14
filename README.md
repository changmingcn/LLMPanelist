# LLMPanelist · 多模型会商

**让三家模型各写一份方案，匿名投票选出底稿，再把其他方案里的好办法逐条挑出来。** 最后两家模型先盲读原稿与整合稿，再核对每一项改动。主持人负责分发材料和报告结果，没有投票权。

[计票规则](#计票规则) · [离线演示](#离线演示) · [安装技能](#安装技能) · [实际会商](#实际会商) · [Protocol and adapters](references/panel-v3.md)

> A three-family panel for Claude, GPT and Gemini. Each family writes a proposal and votes on all three. The winning family merges individual measures. The other two compare both versions blind, then check the changes against the evidence. [English guide](references/panel-v3.md)

## 计票规则

三家各自匿名评完全部三份方案，包括自家方案。每家把三稿排出先后，第一名得 **3 分**，第二名 **2 分**，第三名 **1 分**。三家积分相加，总分最高的方案成为整合底稿。每份方案得 3 至 9 分，全部积分合计 18 分。

| 方案 | 评委一 | 评委二 | 评委三 | 积分合计 |
| --- | ---: | ---: | ---: | ---: |
| 甲 | 3 | 3 | 1 | **7** |
| 乙 | 2 | 2 | 3 | **7** |
| 丙 | 1 | 1 | 2 | 4 |

这个例子中甲乙并列。甲虽然拿到两次第一，也不能单独胜出。百分制分项评分帮助每位评委排序，单家评分相同时由该评委排出先后并说明理由。总分并列时保留并列，不用百分制均分或第一名次数加赛。单项措施另行提名，不影响方案积分。升级前创建的会商沿用原规则。

## 离线演示

在 macOS 或 Linux 上使用 Python 3.10 及以上版本。演示只用标准库，无需联网、账号或密钥。

```sh
git clone https://github.com/changmingcn/LLMPanelist.git llmpanelist
cd llmpanelist
python3 scripts/panel.py demo sessions/demo
python3 scripts/panel.py verify sessions/demo
cat sessions/demo/results/summary.md
```

演示用脚本模拟三家回答。题目是设计一套不改动原文的数字核对工具。“逐条登记”以 3 + 3 + 2 = 8 分胜出，另一份方案的“用 29.9 和 30.1 检查门槛附近的舍入”也得到两家支持。打开 `results/merge-ledger.md`，可以看到它怎样进入整合稿。每场会商随机分配方案代号，重复演示请换一个新目录。

## 安装技能

仓库根目录就是技能目录。将整个仓库克隆到所用客户端的技能目录下，目录名用 `llmpanelist`。以下两条命令按需选用。

```sh
# Codex
git clone https://github.com/changmingcn/LLMPanelist.git "${CODEX_HOME:-$HOME/.codex}/skills/llmpanelist"

# Claude Code
git clone https://github.com/changmingcn/LLMPanelist.git "$HOME/.claude/skills/llmpanelist"
```

打开新的会话后，可以这样提问。

> 用 llmpanelist 会商一套数字核对流程。每个结论都要能追溯到原文，不能自动改稿。先给我看题卡和三家的分工。

## 实际会商

从仓库根目录开始。可以把示例题卡换成自己的 Markdown 文件，在 `## 硬约束` 下逐条列出必须满足的条件。用重复的 `--evidence 文件名` 传入各家都可以阅读的 UTF-8 文本。

```sh
python3 scripts/panel.py init sessions/review --question examples/question.md
python3 scripts/panel.py status sessions/review
python3 scripts/panel.py packet sessions/review author-1 > sessions/packet.json
```

把 `packet.json` 的内容单独交给状态中指定的模型家族，保存它的原始回答，再执行下列命令。

```sh
python3 scripts/panel.py submit sessions/review author-1 sessions/answer.txt
python3 scripts/panel.py status sessions/review
```

按提示继续。每个任务包都用新会话。复核分两步，先封存盲选结果，再开放逐项清单。也可使用[自动调用接口](references/panel-v3.md#automated-dispatch)。标准流程共九个角色任务，通常需要十一份回答，纠错和复审会增加调用次数。

| 想了解什么 | 查看会商目录中的文件 |
| --- | --- |
| 谁胜出，哪一版可以用 | `results/summary.md` |
| 各家怎样评分、排序和给分 | `results/scores.md` |
| 哪些措施被提名，最后有没有采纳 | `results/nominations.md` 和 `results/merge-ledger.md` |
| 两家复核者发现了什么 | `results/checks.md` |
| 完整记录和方案贡献 | `results/record.json` 和 `results/contributions.md` |

最高积分并列时，会商交付并列报告和原稿。只有一份方案获准交付时，正文为 `results/final-plan.md`。请以报告中的结论和条件为准。

## 版本与边界

此独立版沿用会商协议 v3 的计票、整合、复核和结果校验代码。发布版用文件或自选的 Python 适配器传递材料，省去了原环境的私人配置、旧协议、平台专用沙箱和用量记账。模型身份与会话隔离由主持人负责。匿名编号无法完全掩盖文风。

会商目录包含原始材料、回答和代号映射，请保留在本地。只有明确选择联网适配器或手动发送时才会向模型传递材料。发送前请核对数据授权和费用。

开发测试可在已安装 pytest 的环境中运行 `python3 -m pytest -q`。
