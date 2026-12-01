# 汇总通知队列注册表迁移与运维说明

## 目的

小时/每日汇总通知队列从 Redis `SCAN` 发现逐步迁移到 ZSET 注册表。消费者通过固定大小的字典序分页读取注册队列，避免把“SCAN 返回页中 Python 只取前 N 个 key”误当成无遗漏分页。

## Redis Key

- `notification_queue_registry:hourly`：小时队列注册表。
- `notification_queue_registry:daily`：每日队列注册表。
- `notification_queue_registry:{frequency}:scan_cursor`：历史/旧版本队列渐进回填游标。
- `notification_queue_registry:{frequency}:page_cursor`：注册表字典序分页游标。
- `notification_queue_registry:{frequency}:lock`：消费者发现锁，使用随机 token fencing。

注册表最多容纳 100,000 个队列成员。只有主队列 `LLEN=0` 且 processing `ZCARD=0` 时才允许删除成员。死信列表是审计保留区，不属于待消费工作，不阻止注销。

## 原子性边界

1. 新生产者在一个 Lua 脚本中完成主队列 `LPUSH`、注册表 `ZADD` 和队列 TTL 更新。
2. 容量达到上限且无法回收空闲成员时，Lua 返回负值；调用方沿用实时通知降级路径，不静默丢弃通知。
3. ACK、死信迁移和空队列清理在 Lua 中检查主队列与 processing 是否均为空，再删除 claim sequence 并注销注册项。
4. 注册表分页、游标更新和发现锁 token 校验在同一 Lua 中完成。锁过期的旧 Worker 不能覆盖新 Worker 的分页游标。
5. 字典序分页使用固定 score，单页最多 100 个成员；到尾后回绕。游标后方新登记的队列会在下一轮回绕时被发现。
6. processing-only 队列继续留在注册表中，直到租约被回收并 ACK/死信，或运维确认清理。

## 历史队列与滚动升级

消费者每轮仍执行一页旧格式 `SCAN`，把返回页中的所有有效主队列/processing key 转换为基础队列名并幂等登记；不在 Python 侧截断返回页。回填游标持续循环，而不是永久停止，以兼容滚动升级期间仍运行的旧生产者。

**重要限制：Redis 的 SCAN `COUNT` 只是提示，不是返回条数硬上限。Redis 客户端会先接收并物化 SCAN 返回页，因此历史回填阶段仍存在单次响应较大的瞬时内存风险。本机制不声称能对 SCAN 单次响应提供严格内存上限。** 注册表接管后，日常消费者分页本身固定为每页 100 个队列。

部署时应尽量同时升级生产者和消费者。旧生产者仍可通过持续 SCAN 回填被发现，但短生命周期旧队列若在 SCAN 遍历到它之前就过期，无法由回填机制恢复。发布窗口应避免长时间混跑，并监控队列长度和回填游标。

## 上线前检查

1. 先在隔离 Redis DB14 运行 `tests/test_redis_integration.py` 中通知队列注册表相关集成测试。
2. 部署代码后观察两个注册表的 `ZCARD`，确认远低于 100,000。
3. 观察 `scan_cursor` 是否持续变化，确认旧队列回填持续推进。
4. 观察 `page_cursor` 是否循环推进，确认注册队列可以持续被处理。
5. 对仍有 processing 项的队列，确认注册表成员未被删除；租约到期后确认回收、ACK/死信和注销符合预期。
6. 检查应用日志中的“通知队列注册表容量已满”与“通知队列已满或注册表容量达到上限”信息。出现时先确认空闲成员是否持续被清理，不要直接提高容量掩盖积压。
7. 在真实生产 Redis 上完成回填/消费验证之前，不得关闭 Issue #261 或宣称迁移完成。

## 回滚

代码回滚到旧消费者/生产者不需要删除注册表 key；旧代码会忽略这些 key，原队列数据格式未改变。回滚后保留注册表 key 供后续再次部署复用。不要在回滚时删除主队列、processing、claim sequence 或死信数据。
