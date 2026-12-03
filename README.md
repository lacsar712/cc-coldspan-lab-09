# cc-coldspan-lab · 冷链跨段中转台

其他垂类 · 冷链药品中转合规。

- 后端：Litestar + Uvicorn + SQLite  
- 前端：多 HTML 真翻页 + 右侧冰青抽屉  
- 端口：**13100**  
- 账号：`dispatcher` / `coldspan`（写）或 `observer` / `coldspan`（只读）

## 主链八页

廊道名册 → 到件收货 → 记录仪绑箱 → 超温事件 → 扣留匣 → 放行证 → 路段铅封 → 交班贯验

跨表联检读口走 `/api/linkage/*` 与页面「跨表联检」面板，禁止单点冒充齐套。

## 放行证签发席

鹭冷柜06 初始态：正式证 `RC-FORM-LU-06` 已签发，草案 `RC-LU-06` 还躺在库里（两行并存）。

签发席四步（放行证页）：

1. 打开草案：`/api/releases/drafts`（草案角）
2. 签正式：`POST /api/releases/{id}/issue` —— 同事务作废草案、旧正式让位归档、旁路双写指纹影子
3. 证列表核草案是否还在：`/api/releases` 只读正式集合，草案角应为空
4. 证详情对证号：`/api/releases/{id}` 与 `/api/releases/snapshot/{cert_no}`

验收口径：签发后草案消失、库里不两行并存、颜色与库一致、同一证号不落第二张正式。
着色对账走 `GET /api/releases/reconcile/{box_code}`（只读，颜色不得当库用）。

## 并发回归

```bash
python scripts/race_cs_09.py            # 自起临时库与服务
python scripts/race_cs_09.py --base-url http://127.0.0.1:13100
```


## 本地

```powershell
cd claude-workspace\scripts
python _smoke_lab_access.py --dir ..\cc-coldspan-lab --keep-up
# http://127.0.0.1:13100/login
```
