# 体育赛事编排调度服务

赛程主管、裁判组和代表队通过调度服务管理比赛项目、场次编排、成绩录入和排名计算，确保每个赛项的赛程不冲突、成绩可溯源。

运行 `make setup` 安装依赖，`make run` 启动服务。OpenAPI 规范位于 `/openapi.json`，交互式接口文档位于 `/docs`。运行 `make test` 检查服务契约。

```sh
curl http://127.0.0.1:8000/api/health
curl -X POST http://127.0.0.1:8000/api/dispatch/jobs -H 'Content-Type: application/json' -d '{"reference":"RADIO-017","message":"发送排期"}'
curl -X POST http://127.0.0.1:8000/api/dispatch/claim -H 'Content-Type: application/json' -d '{"worker":"node-01"}'
curl http://127.0.0.1:8000/api/dispatch/jobs
```

用领取响应中的 `id` 与 `token` 向 `POST /api/dispatch/jobs/{id}/ack` 发送完成回执。租约有效期为 60 秒。重复投递相同编号及内容会返回原记录，编号冲突或租约失效返回 HTTP 409。数据保存在 `backend/runtime/`。`POST /api/intake/{模块}` 按各模块的字段契约登记资料。

## 申诉案件独立存储迁移

申诉案件从按模块整组 JSON（`modules.protest`）迁移为按案件独立保存的 SQLite 表（`protest_case`）。原案号、申诉方、争议场次和原模块 id 都保留为别名，迁移前后按 `/api/protest/{原案号或原 id}` 读取都会落到同一案件，不会换号或转给另一组。

- 迁移按批次（如 `P18`）逐案写入，进程启动时自动继续未完成批次；每条记录写入前用来源摘要与仲裁施加状态判重，重启不会复制案号。
- 仲裁动作在 `protest_arbitration` 登记幂等键，实际施加的场次冻结写入 `protest_slot_freeze`（主键为案件号 + 场次）。同一仲裁重放只办一次，场次冻结不会重复施加。
- 迁移完成前到达的仲裁会先按原案号就地导入案件再施加；之后继续迁移只补状态，不回灌覆盖仲裁结果。

```sh
# 回填/继续（可带 limit 或 stop_after 模拟中断）
curl -X POST http://127.0.0.1:8000/api/protest-migration/backfill -H 'Content-Type: application/json' -d '{"batch":"P18","stop_after":2}'
curl http://127.0.0.1:8000/api/protest-migration/state
# 迁移完成后签发核对回执
curl -X POST http://127.0.0.1:8000/api/protest-migration/receipt
# 切换：校验回执并把可重排案号与场次写入场次编排；故障后重试幂等
curl -X POST http://127.0.0.1:8000/api/protest-migration/switch -H 'Content-Type: application/json' -d '{}'
# 场次编排对账（可按 slot_id 过滤）
curl 'http://127.0.0.1:8000/api/protest-migration/reconcile?slot_id=5'
```

核对回执包含案件数、每个案件的案号/申诉方/争议场次/仲裁施加次数、实际冻结场次和可重排案号+场次清单，并带内容摘要。切换前校验摘要与批次，摘要不一致或迁移未完成时拒绝切换；切换中断后已保存的关联保留，重试继续补齐。切换后场次编排按关联的案号与场次对账，受冻结的场次在关联办结前不能再发布，办结后记录一次重排尝试。

兼容接口：`GET /api/protest-migration/legacy/{原案号}` 读取案件详情，`POST /api/protest-migration/legacy/{原案号}/actions` 携带 `{"action":"仲裁申诉","values":{"仲裁结果":"…"},"request_id":"…"}` 继续仲裁；原 `/api/protest/{id}/actions` 接口同样可用。

