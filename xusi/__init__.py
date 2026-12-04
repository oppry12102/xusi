"""墟司（xusi）—— 墟寻（xuseek）智能体的管理面。

一个自洽目录管理多个自主体：创建/启停/暂停/删除，经**管理邮箱**投信/收信。
彻底本地化管理：互联由 xuseek 内核自己完成（根智能体 + [[roots]] 出生交割，
见内核 docs/interconnect.md），xusi 不参与、不设公告板。

与 agent 之间**只有一条写通道**：管理邮箱（内核 v2.7.79 起信箱即事实账——
投信 = 向 data/facts.db 追加 mail 行，收信 = 读同账本 outbox 行）。
其余界面：不 import xuseek 代码、不调 xuseek CLI、不反代（/px /svc）、
不改写 config.toml（仅创建时渲染一次出生配置）。观察一律读 agent 的落盘文件
（data/events.jsonl、事实账 facts.db、会话存档 data/sessions/）——内核 v2.10.12
起观察台移出内核，xusi 不依赖 agent HTTP、不签发观察 token。systemd 进程/信号
是宿主职责，不算通信。
"""
__version__ = "2.6.4"
