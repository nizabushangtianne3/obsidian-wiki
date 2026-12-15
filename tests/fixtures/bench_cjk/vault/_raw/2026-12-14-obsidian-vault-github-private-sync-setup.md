---
title: 知识库私有仓库同步落地方案
summary: 知识库从"仅本地"改为"私有仓库自动备份"的完整落地：建库、sync-setup、Stop 钩子后台 sync、网络抖动重试、insteadOf 绕开第三方代理。
source: bench-fixture
---
# 知识库私有仓库同步落地方案

知识库从"仅本地"改为"私有仓库自动备份"的完整落地：建库、sync-setup、
Stop 钩子后台 sync、网络抖动重试、insteadOf 绕开第三方代理、共享指令三处同步。

- [[obsidian-wiki-architecture]]
