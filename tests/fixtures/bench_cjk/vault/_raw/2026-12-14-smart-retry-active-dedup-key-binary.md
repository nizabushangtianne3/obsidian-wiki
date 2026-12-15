---
title: smart-retry 活动去重键二进制化记录
summary: 活动键计算从三份方言 SQL 上收到 Java 侧统一编码；记录 H2 不支持 convert_to、USING utf8mb4、UTL_RAW，以及 Integer 等于常量恒为假的两个根因。
source: bench-fixture
---
# smart-retry 活动去重键二进制化记录

活动键计算从三份方言 SQL 上收到 Java 侧统一编码；记录 H2 不支持
convert_to、USING utf8mb4、UTL_RAW，以及 Integer 等于常量恒为假的两个根因。

- [[smart-retry]]
