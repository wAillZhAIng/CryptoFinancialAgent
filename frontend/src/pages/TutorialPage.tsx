import React, { useState } from "react";
import {
  AlertTriangle,
  BookOpen,
  Check,
  CheckCircle2,
  Copy,
  KeyRound,
  Rocket,
  Send,
  ShieldCheck,
  Wallet,
} from "lucide-react";
import {
  SUPPORT_TELEGRAM_HANDLE,
  SUPPORT_TELEGRAM_URL,
  type DepositConfig,
} from "../lib/api";

type GuideTab = "quickstart" | "binance" | "okx" | "bybit" | "glossary" | "legal";

export function TutorialPage({
  depositConfig,
  onNavigate,
  onToast,
}: {
  depositConfig: DepositConfig | null;
  onNavigate: (page: "billing" | "strategy" | "backtest" | "security") => void;
  onToast: (msg: string, type?: "ok" | "err") => void;
}) {
  const [tab, setTab] = useState<GuideTab>("quickstart");
  const [copiedIp, setCopiedIp] = useState(false);

  const whitelistIp =
    depositConfig?.public_egress_ip || window.location.hostname || "127.0.0.1";
  const tgHandle = depositConfig?.support_telegram_handle || SUPPORT_TELEGRAM_HANDLE;
  const tgUrl = depositConfig?.support_telegram_url || SUPPORT_TELEGRAM_URL;

  function copyIp() {
    navigator.clipboard?.writeText(whitelistIp);
    setCopiedIp(true);
    onToast("白名单 IP 已复制", "ok");
    setTimeout(() => setCopiedIp(false), 1800);
  }

  const tabs: { id: GuideTab; label: string }[] = [
    { id: "quickstart", label: "① 新手 4 步快速上手" },
    { id: "binance", label: "② 币安 (Binance) API 教程" },
    { id: "okx", label: "③ 欧易 (OKX) API 教程" },
    { id: "bybit", label: "④ Bybit API 教程" },
    { id: "glossary", label: "⑤ 充值说明 & 小白术语词典" },
    { id: "legal", label: "⑥ 服务条款、隐私与免责声明" },
  ];

  return (
    <div className="space-y-6">
      {/* Header Banner */}
      <div className="bg-gradient-to-r from-[#111622] via-[#131c33] to-[#111622] border border-indigo-500/30 rounded-2xl p-6 flex flex-wrap items-center justify-between gap-4">
        <div className="space-y-1.5">
          <div className="flex items-center gap-2">
            <BookOpen className="w-5 h-5 text-indigo-400" />
            <h1 className="text-xl font-bold text-slate-100">
              新手零基础使用教程 & 交易所 API 获取指南
            </h1>
          </div>
          <p className="text-xs text-slate-300 leading-relaxed max-w-3xl">
            本平台是纯自动化量化工具，<b>绝不托管您的资金、绝不索要提币权限</b>。按下面教程 5
            分钟即可完成「绑只读交易密钥 → 充燃料费 → 回测验证 → 启动 24 小时自动机器人」。
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <a
            href={tgUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="flex items-center gap-2 bg-sky-500/15 hover:bg-sky-500/25 border border-sky-500/35 rounded-xl px-3.5 py-2 text-xs text-sky-200 font-semibold transition"
          >
            <Send className="w-4 h-4 text-sky-400 shrink-0" />
            <div>
              <div className="text-[10px] text-sky-300/80">官方 Telegram 客服</div>
              <div className="font-mono font-bold text-sky-200">@{tgHandle}</div>
            </div>
          </a>
          <div className="flex items-center gap-2 bg-[#0b0e14] border border-emerald-500/30 rounded-xl px-3.5 py-2 text-xs">
            <ShieldCheck className="w-4 h-4 text-emerald-400 shrink-0" />
            <div>
              <div className="text-[10px] text-slate-400">本平台专属白名单出口 IP</div>
              <div className="font-mono font-bold text-emerald-300">{whitelistIp}</div>
            </div>
            <button
              onClick={copyIp}
              className="ml-2 px-2.5 py-1 rounded-lg bg-emerald-600/20 hover:bg-emerald-600/35 text-emerald-300 font-semibold inline-flex items-center gap-1 cursor-pointer"
            >
              {copiedIp ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
              {copiedIp ? "已复制" : "复制"}
            </button>
          </div>
        </div>
      </div>

      {/* Category Tab Strip */}
      <div className="flex flex-wrap gap-2">
        {tabs.map((item) => (
          <button
            key={item.id}
            onClick={() => setTab(item.id)}
            className={`px-4 py-2 rounded-xl text-xs font-bold border transition cursor-pointer ${
              tab === item.id
                ? "bg-indigo-600 text-white border-indigo-500 shadow-lg shadow-indigo-600/20"
                : "bg-[#111622] text-slate-300 border-[#1f283d] hover:border-indigo-500/40"
            }`}
          >
            {item.label}
          </button>
        ))}
      </div>

      {/* TAB 1: 4-Step Quickstart */}
      {tab === "quickstart" && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
          {[
            {
              step: "STEP 1",
              title: "开启 2FA 与 Telegram 告警",
              icon: <ShieldCheck className="w-5 h-5 text-indigo-400" />,
              desc: "强烈建议在「安全与管理」开启 Google Authenticator 动态验证码（2FA），并绑定您的 Telegram Chat ID，这样充值到账、燃料不足、触发风控都会秒级推送到手机。",
              actionText: "前往安全与告警设置 →",
              target: "security" as const,
            },
            {
              step: "STEP 2",
              title: "获取并绑定交易所 API Key（只开交易，严禁提币）",
              icon: <KeyRound className="w-5 h-5 text-emerald-400" />,
              desc: "新手建议先用「模拟演示校验 (Paper)」或交易所免费「测试网 (Testnet)」练手；熟悉后再切主网实盘。点击上方 ②③④ 标签可看币安/欧易/Bybit 逐图级获取步骤。",
              actionText: "前往账本与密钥绑定 →",
              target: "billing" as const,
            },
            {
              step: "STEP 3",
              title: "用 USDT (TRC-20) 自动充值燃料费",
              icon: <Wallet className="w-5 h-5 text-amber-400" />,
              desc: "在「账本与密钥」选择充值金额并生成专属支付单。系统会分配一个精确带小数的金额（例如 100.03 USDT），用钱包或交易所扫码转账，链上确认后约 10 秒自动到账（同时邀请人自动得 5% 返利）。",
              actionText: "前往 TRC-20 充值面板 →",
              target: "billing" as const,
            },
            {
              step: "STEP 4",
              title: "先跑回测验证，再 3 步上线 24/7 机器人",
              icon: <Rocket className="w-5 h-5 text-cyan-400" />,
              desc: "先在「回测 & AI外脑」看策略扣完滑点和手续费后在样本外 (OOS) 的真实表现；满意后去「策略市场」选策略、设好单笔最大金额上限，一键启动即可 24 小时自动盯盘。",
              actionText: "前往策略市场部署 →",
              target: "strategy" as const,
            },
          ].map((card) => (
            <div
              key={card.step}
              className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5 flex flex-col justify-between gap-4"
            >
              <div className="space-y-2.5">
                <div className="flex items-center justify-between">
                  <span className="px-2.5 py-0.5 rounded-full bg-indigo-500/15 text-indigo-300 text-[11px] font-bold">
                    {card.step}
                  </span>
                  {card.icon}
                </div>
                <h2 className="text-base font-bold text-slate-100">{card.title}</h2>
                <p className="text-xs text-slate-300 leading-relaxed">{card.desc}</p>
              </div>
              <button
                onClick={() => onNavigate(card.target)}
                className="self-start px-3.5 py-2 rounded-xl bg-indigo-600/20 hover:bg-indigo-600/35 border border-indigo-500/40 text-indigo-300 text-xs font-semibold cursor-pointer"
              >
                {card.actionText}
              </button>
            </div>
          ))}
        </div>
      )}

      {/* TAB 2: Binance API Guide */}
      {tab === "binance" && (
        <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-6 space-y-5 text-xs leading-relaxed">
          <div className="flex items-center justify-between flex-wrap gap-2">
            <h2 className="text-base font-bold text-amber-300">
              币安 (Binance) API Key & Secret 获取完整步骤
            </h2>
            <span className="px-2.5 py-1 rounded-full bg-amber-500/15 text-amber-300 border border-amber-500/30 font-semibold">
              Broker 返佣前缀自动注入: x-CA_BN01-
            </span>
          </div>

          <div className="p-4 rounded-xl bg-rose-500/10 border border-rose-500/35 text-rose-200 flex items-start gap-2.5">
            <AlertTriangle className="w-4 h-4 text-rose-400 shrink-0 mt-0.5" />
            <div>
              <b>安全铁律：绝对不要勾选「允许提现」或「允许万向划转」！</b>
              本系统绑定时会自动体检您的密钥，如果检测到提币/划转权限，将直接拒绝绑定（返回 403）以保护您的资金安全。
            </div>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
            <div className="bg-[#0b0e14] border border-[#1f283d] rounded-xl p-4 space-y-2.5">
              <h3 className="text-sm font-bold text-emerald-400">A. 免费测试网（推荐新手先练手）</h3>
              <ol className="list-decimal list-inside space-y-2 text-slate-300">
                <li>
                  打开币安现货测试网官方地址：<code className="text-indigo-300">https://testnet.binance.vision</code>
                </li>
                <li>点击 <b>Log In with GitHub</b> 登录（系统会自动赠送测试用 BTC/USDT 假币）。</li>
                <li>点击 <b>Generate HMAC_SHA256 Key</b>，输入任意备注名（如 <code>CryptoAgent</code>）。</li>
                <li>
                  页面立即显示 <b>API Key</b> 和 <b>Secret Key</b>（Secret 只显示一次，请立刻复制！）。
                </li>
                <li>
                  回到本平台「账本与密钥」→ 校验模式选 <b>真实交易所校验 (CCXT)</b> → 网络选 <b>测试网 (Testnet)</b> → 交易所选 <b>Binance</b> → 粘贴提交即可。
                </li>
              </ol>
            </div>

            <div className="bg-[#0b0e14] border border-[#1f283d] rounded-xl p-4 space-y-2.5">
              <h3 className="text-sm font-bold text-amber-300">B. 币安实盘主网（真钱交易）</h3>
              <ol className="list-decimal list-inside space-y-2 text-slate-300">
                <li>登录币安官网 → 点击右上角个人头像 → 进入 <b>API 管理（API Management）</b>。</li>
                <li>点击 <b>创建 API</b> → 选择 <b>系统生成的（HMAC）</b> → 给标签命名（如 <code>CryptoAgent</code>）并完成安全验证。</li>
                <li>点击刚创建的 API 右上角 <b>编辑权限</b>：</li>
                <li className="pl-4 text-emerald-300">
                  ✓ 勾选：<b>允许读取</b> + <b>允许现货及杠杆交易</b>（如需做合约再勾「允许合约」）。
                </li>
                <li className="pl-4 text-rose-300">
                  ✕ 严禁勾选：<b>允许提现</b>、<b>允许万向划转</b>。
                </li>
                <li>
                  在「IP 访问限制」中选 <b>限制只对受信任 IP 的访问</b>，填入本平台白名单 IP：
                  <code className="text-emerald-300 ml-1">{whitelistIp}</code>，点保存。
                </li>
                <li>将 API Key 与 Secret Key 粘贴到本平台（网络选 <b>实盘主网 Live</b>）完成加密绑定。</li>
              </ol>
            </div>
          </div>
        </div>
      )}

      {/* TAB 3: OKX API Guide */}
      {tab === "okx" && (
        <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-6 space-y-5 text-xs leading-relaxed">
          <div className="flex items-center justify-between flex-wrap gap-2">
            <h2 className="text-base font-bold text-slate-100">
              欧易 (OKX) API Key + Secret + Passphrase 获取步骤
            </h2>
            <span className="px-2.5 py-1 rounded-full bg-indigo-500/15 text-indigo-300 border border-indigo-500/30 font-semibold">
              注意：OKX 额外多一个 Passphrase 口令
            </span>
          </div>

          <div className="bg-[#0b0e14] border border-[#1f283d] rounded-xl p-5 space-y-3">
            <ol className="list-decimal list-inside space-y-2.5 text-slate-300">
              <li>
                登录 OKX 官网：如需先用假币测试，先在顶部菜单点击 <b>交易 → 模拟交易（Demo Trading）</b> 切换至模拟盘模式；实盘则保持默认模式。
              </li>
              <li>点击右上角个人头像 → 选择 <b>API</b> → 点击 <b>申请 V5 API</b>。</li>
              <li>API 名称填写 <code>CryptoAgent</code>，用途选择 <b>API 交易</b>。</li>
              <li>
                <b>设置密码（Passphrase）</b>：这是你为这组 API 单独设的一串口令（<b>不是你的 OKX 登录密码</b>），请牢记并稍后填进本平台的 <b>OKX Passphrase</b> 栏。
              </li>
              <li>
                IP 白名单填入本平台专属 IP：<code className="text-emerald-300">{whitelistIp}</code>。
              </li>
              <li>
                <b>权限勾选</b>：只勾选 <b className="text-emerald-300">读取 + 交易</b>；
                <b className="text-rose-400">严禁勾选「提币」</b>！
              </li>
              <li>
                完成短信/谷歌验证后，复制页面生成的 <b>APIKey</b> 和 <b>SecretKey</b>，连同你刚设的 <b>Passphrase</b> 一并粘贴到本平台「账本与密钥」绑定。
              </li>
            </ol>
          </div>
        </div>
      )}

      {/* TAB 4: Bybit API Guide */}
      {tab === "bybit" && (
        <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-6 space-y-5 text-xs leading-relaxed">
          <h2 className="text-base font-bold text-amber-200">
            Bybit API Key & Secret 获取完整步骤（支持 Testnet & 主网）
          </h2>

          <div className="bg-[#0b0e14] border border-[#1f283d] rounded-xl p-5 space-y-3">
            <ol className="list-decimal list-inside space-y-2.5 text-slate-300">
              <li>
                测试网访问 <code className="text-indigo-300">https://testnet.bybit.com</code>，实盘访问官网并登录。
              </li>
              <li>点击右上角头像 → 进入 <b>API 管理（API）</b> → 点击 <b>创建新密钥（Create New Key）</b>。</li>
              <li>选择 <b>系统生成的 API 密钥（System-generated API Keys）</b>。</li>
              <li>
                API 密钥用途选择 <b>API 交易</b>，名称填 <code>CryptoAgent</code>，权限选 <b>读写（Read-Write）</b>。
              </li>
              <li>
                选择 <b>仅限特定 IP 访问</b> 并填入：<code className="text-emerald-300">{whitelistIp}</code>。
              </li>
              <li>
                下方权限勾选框：
                <span className="text-emerald-300 font-semibold">
                  只勾选「统一交易账户 → 合约订单 / 现货交易」
                </span>
                ；<span className="text-rose-400 font-semibold">严禁勾选「资产 / 提币 / 划转 (Wallet / Account Transfer)」</span>！
              </li>
              <li>提交验证后复制 <b>API Key</b> 与 <b>API Secret</b>，粘贴到本平台完成绑定。</li>
            </ol>
          </div>
        </div>
      )}

      {/* TAB 5: TRC-20 Deposit Guide & Beginner Glossary */}
      {tab === "glossary" && (
        <div className="space-y-5">
          {/* TRC-20 Decimal Matching Guide */}
          <div className="bg-[#111622] border border-amber-500/30 rounded-2xl p-5 space-y-3 text-xs leading-relaxed">
            <h2 className="text-sm font-bold text-amber-300 flex items-center gap-2">
              <Wallet className="w-4 h-4" />
              USDT (TRC-20) 唯一尾数自动充值防错指南（必看！）
            </h2>
            <ul className="space-y-2 text-slate-300">
              <li className="flex items-start gap-2">
                <CheckCircle2 className="w-4 h-4 text-emerald-400 shrink-0 mt-0.5" />
                <span>
                  <b>为什么金额带两位小数（如 100.03 USDT）？</b> 因为系统用这个独一无二的小数尾数在 TRON 区块链上自动识别“这笔钱是您充的”，无需人工审核，链上确认后 10 秒自动到账燃料费！
                </span>
              </li>
              <li className="flex items-start gap-2">
                <AlertTriangle className="w-4 h-4 text-amber-400 shrink-0 mt-0.5" />
                <span>
                  <b>从交易所提币务必加上提币手续费！</b> 例如支付单要求实收 <b className="text-amber-300">100.03 USDT</b>，而币安/欧易 TRC-20 提币会扣 1 USDT 手续费，那您在交易所提币框里就要填 <b className="text-emerald-300">101.03 USDT</b>，确保「实际到账金额」严格等于 100.03！
                </span>
              </li>
              <li className="flex items-start gap-2">
                <CheckCircle2 className="w-4 h-4 text-indigo-400 shrink-0 mt-0.5" />
                <span>
                  <b>不小心转错了金额怎么办？</b> 钱不会丢！在充值记录里点击该订单提交您的 <b>TxHash（交易哈希）</b>，管理员在后台核对链上进账池后可一键给您人工补发对应燃料费。
                </span>
              </li>
            </ul>
          </div>

          {/* Beginner Glossary */}
          <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5">
            <h2 className="text-sm font-bold text-slate-100 mb-4">小白必懂量化术语词典</h2>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
              {[
                ["bps（基点）", "1 bps = 0.01%（万分之一）。所以 10 bps = 0.10%，5 bps = 0.05%，4 bps = 0.04%。"],
                ["Reduce-Only（只减仓）", "当您的燃料费余额低于警戒线，或 AI 判定市场极端高危时触发：禁止开新仓，但允许平掉已有持仓，既保护资金又防止欠费。"],
                ["OOS（样本外验证）", "把最后 30% 的历史行情单独切出来当「盲考卷」。如果策略在全周期和 OOS 都稳定，说明不是死记硬背历史行情（过拟合）。"],
                ["最大回撤（Max Drawdown）", "历史上从最高盈利点跌到最低点最多浮亏过百分之几，数字越小代表策略越稳健。"],
                ["夏普比率（Sharpe Ratio）", "收益风险性价比。通常 <1 偏弱，1~2 良好，>2 属于非常优秀的稳健策略。"],
                ["EMA 12 / EMA 26（均线）", "短期和长期平滑平均价。短均线上穿长均线代表短期走强，下穿代表走弱。"],
                ["AI 宏观状态外脑", "AI 绝不直接乱下单！它只定时给大盘做体检：波动过大自动半仓（DEFENSIVE）、熊市禁开多（HALT_LONG）、黑天鹅强制只减仓（HALT_ALL）。"],
                ["燃料费（Credits）& 5% 返利", "您每笔盈利/成交只按极低基点扣燃料费；分享邀请码带来的新客户每次充值您都得 5% 返利，满 100 Credits 可一键转入燃料费抵扣。"],
              ].map(([term, meaning]) => (
                <div
                  key={term}
                  className="rounded-xl bg-[#0b0e14] border border-[#1f283d] p-3.5 space-y-1"
                >
                  <div className="font-bold text-indigo-300">{term}</div>
                  <div className="text-slate-300 leading-relaxed">{meaning}</div>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}

      {/* TAB 6: Legal, Privacy & Risk Disclaimer */}
      {tab === "legal" && (
        <div className="space-y-4">
          <div className="bg-[#111622] border border-amber-500/35 rounded-2xl p-5 space-y-3 text-xs text-slate-300 leading-relaxed">
            <h2 className="text-sm font-bold text-amber-300 flex items-center gap-2">
              <AlertTriangle className="w-4 h-4" />
              数字资产自动化交易风险免责声明 (Risk Disclaimer)
            </h2>
            <p>
              1. <b>非托管软件工具属性：</b>CryptoAgent Pro 仅提供自动化行情分析、策略回测及交易所 API
              信号路由软件服务，不持有、不托管、不挪用任何用户的加密货币或法币本金。您的交易资金始终存放于您本人名下的第三方交易所账户内。
            </p>
            <p>
              2. <b>无收益承诺：</b>历史回测收益（包括样本外 OOS 指标）及过往实盘表现不代表未来收益。数字资产市场具有极高波动性、流动性断裂及交易所 API
              异常风险，您需自主承担全部盈亏责任。
            </p>
            <p>
              3. <b>实盘安全边界：</b>严禁向本平台绑定开启“提币 / 划转权限”的 API Key。如遇极端行情，请随时使用顶部红色{" "}
              <b>KILL ALL</b> 一键熔断并前往交易所后台核查持仓与挂单。
            </p>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-xs text-slate-300 leading-relaxed">
            <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5 space-y-2.5">
              <h3 className="text-sm font-bold text-slate-100">服务条款摘要 (Terms of Service)</h3>
              <p>· <b>燃料费（Credits）性质：</b>预付 Credits 及套餐订阅费仅用于抵扣本平台软件服务费与算力配额，一经消耗不予现金退款；邀请返利仅限满 100 Credits 后单向转入燃料费账户使用，不支持直接提现。</p>
              <p>· <b>反作弊与公平使用：</b>同一交易所 UID 仅允许绑定一个平台账户，禁止批量脚本滥用接口、绕过风控或利用测试网模拟功能进行恶意攻击。</p>
              <p>· <b>合规地域限制：</b>用户应自行确保所在司法辖区允许使用加密资产自动化交易软件。</p>
            </div>

            <div className="bg-[#111622] border border-[#1f283d] rounded-2xl p-5 space-y-2.5">
              <h3 className="text-sm font-bold text-slate-100">数据安全与隐私政策 (Privacy Policy)</h3>
              <p>· <b>零明文密钥存储：</b>所有交易所 API Secret / Passphrase 均采用 AES-256-GCM 信封加密（每条记录独立 DEK）存储于数据库，且日志系统自动脱敏，任何管理员均无法查看明文。</p>
              <p>· <b>会话与设备控制：</b>您可随时在「安全与管理」页面查看当前在线会话并一键全端踢下线，同时强烈建议开启 Google Authenticator 2FA。</p>
              <div className="pt-2 flex flex-wrap gap-2">
                <button
                  onClick={() => onNavigate("security")}
                  className="px-4 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white font-semibold cursor-pointer"
                >
                  遇到问题？前往提交客服工单 →
                </button>
                <a
                  href={tgUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="px-4 py-2 rounded-xl bg-sky-500/15 hover:bg-sky-500/25 border border-sky-500/35 text-sky-200 font-semibold inline-flex items-center gap-1.5 transition"
                >
                  <Send className="w-3.5 h-3.5" />
                  Telegram 客服 @{tgHandle}
                </a>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
