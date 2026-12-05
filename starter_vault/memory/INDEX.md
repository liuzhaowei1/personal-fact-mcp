# Personal Fact Source Index

> **3-Column Contract**: `| [[filename]] | Topic summary | comma,separated,triggers |`
> - Prefix `⚠️` on rows representing hard behavioral constraints that must be enforced whenever relevant.
> - Never wrap `[[filename]]` in backticks inside column 1.
> - Archive files (`*-归档.md` / `*-archive.md`) stay out of `INDEX.md` and are reached via bare `[[wikilink]]` pointers from their primary file.

## 行为约束

| 文件 | 主题 | 触发词 |
|---|---|---|
| ⚠️ [[style-redline-example]] | Engineering & release safety redlines: never hardcode secrets, never auto-deploy production without explicit approval | deploy,production,release,发布,上线,密钥,secret |

## 工程与环境

| 文件 | 主题 | 触发词 |
|---|---|---|
| [[local-dev-env]] | Local dev environment setup, port allocation, and proxy troubleshooting (links to gateway notes) | dev env,localhost,proxy,ECONNREFUSED,本地开发,代理排查 |
| [[api-gateway-notes]] | Internal API gateway rate limits, retry headers, and auth token rotation rules | api gateway,rate limit,429,token rotation,网关限流,令牌轮换 |

## 项目与知识

| 文件 | 主题 | 触发词 |
|---|---|---|
| [[project-alpha]] | Project Alpha architecture, active milestones, and archive pointer | Project Alpha,Alpha,阿尔法项目,架构 |
