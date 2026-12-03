# CryptoAgent SaaS (M1)

24/7 多交易所自动量化交易商业化 SaaS 骨架（本地 0 成本开发 + Tailscale 跨机模拟 SaaS 验证）。

## 技术栈
- **Python 3.12 + `uv`**（跨平台 `uv.lock`，Windows 本地开发与 Linux 上云无缝一致）
- **FastAPI + Async SQLAlchemy 2.0 + Alembic**
- **Docker Compose**: PostgreSQL 16 + Redis 7
- **安全与商业化能力（M1 已内置）**：
  - IAM：Argon2id 密码哈希、JWT Access Token、可吊销轮换 Refresh Token、TOTP 2FA、审计日志
  - 密钥托管：AES-256-GCM **信封加密（Envelope Encryption）**（本地 `LocalEnvelopeKeyProvider`，上云无缝切 AWS/Aliyun KMS）、强制拦截带提币权限的 API Key、绑定交易所 UID 唯一约束防一账号多开
  - 混合扣费：**交易所 Broker ID 前缀注入** + **平台预充值复式账本（`TOPUP / HOLD / CAPTURE / RELEASE` + 幂等防重扣）**
  - 交易核心：多租户共享行情中心、确定性硬风控防火墙（含余额低于阈值自动切 `reduce_only` 只减仓）、Kill Switch、Paper 模拟撮合器

---

## 快速启动（电脑 A：模拟云端 SaaS 服务端）

### 1. 启动 PostgreSQL 16 + Redis 7（先确保 Docker Desktop 已运行）
```powershell
cd d:\cryptoagent
docker compose up -d
```

### 2. 安装依赖并执行数据库迁移
```powershell
uv sync
uv run alembic upgrade head
```

### 3. 启动 SaaS 后端与 Web 控制台
```powershell
uv run uvicorn cryptoagent.main:app --host 0.0.0.0 --port 8000 --reload
```
本机浏览器打开：`http://127.0.0.1:8000`（API 文档：`http://127.0.0.1:8000/docs`）。

---

## 0 成本 Tailscale 跨机 SaaS 实测（电脑 B 充当外部付费客户）

### 电脑 A（服务端）暴露内网 HTTPS（零公网端口、自动免费 HTTPS 证书）
```powershell
tailscale serve --bg 8000
tailscale serve status
```
你会看到类似 `https://<你的电脑A主机名>.<你的tailnet>.ts.net` 的地址。

### 电脑 B（客户机）验证完整商业闭环
1. 用电脑 B 的浏览器打开 `https://<你的电脑A主机名>.<你的tailnet>.ts.net`。
2. **账号 1（电脑 A 注册）** 自动成为 `admin`，**账号 2（电脑 B 注册）** 为普通 `user`。
3. 电脑 B 开启 **2FA (TOTP)**，重新登录验证 2FA 拦截生效。
4. 电脑 B 点击 **“测试拦截提币权限 Key”**，验证安全防线返回 `403`。
5. 电脑 B 绑定模拟 Key（例如 API Key 填 `uid:bn_8888:key1`），再换账号绑同一个 `uid:bn_8888:key2`，验证 **UID 防一账号多开** 拦截（`409`）。
6. 电脑 A（Admin）在账本面板给电脑 B 邮箱充值 `6` Credits（free 档位 `reduce_only_threshold = 5`）。
7. 电脑 B 创建 `ping_pong_demo` 机器人并点击 **启动 / 手动买 / 手动卖**：
   - 查看订单表中的 `client_order_id` 已自动注入 `x-CA_BN01-...` Broker 前缀；
   - 查看复式账本精确记录 `HOLD -> CAPTURE -> RELEASE`；
   - 当余额扣到 `< 5` 时，机器人自动切换为 **`reduce_only`**，再点“手动买”会被硬风控拦截，但点“手动卖”平掉已有持仓依然放行！

---

## 运行自动化测试
```powershell
uv run pytest -v
uv run ruff check src tests
```
