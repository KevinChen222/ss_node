# ProxyAll 项目指南

> 每次项目更新收尾时，如代码结构、应用场景或配置布局有变化，须同步更新本指南并随本次变更一起提交。

## 每次开始工作前

1. 运行 `git rev-parse --show-toplevel`，核对仓库绝对路径（本机默认维护 `/mnt/shared/codex/proxyall/ss_node`），确认当前目录是本次任务指定的副本。
2. 用 `git remote get-url origin` 确认远端是 GitHub 的 `KevinChen222/ss_node`，运行 `git fetch origin` 后用 `git rev-parse HEAD origin/main` 比对本地与远端主线提交号。
3. 运行 `git status --short --branch` 检查当前分支与工作区状态；若与 `origin/main` 有差异，先用 `git log --left-right --oneline HEAD...origin/main` 和 `git diff HEAD` 查清本地改动，保留现有工作、确认基线后再编辑。

## 应用场景

ProxyAll 是一套面向 Linux 服务器的代理节点、中转与 HTTPS 反代管理工具，围绕以下场景设计：

- **客户端与订阅**：日常客户端以 `sing-box`（含兼容原有 mihomo 订阅的 `sing-box refine`）为主，配合 Sub-Store 管理订阅。节点输出标准分享链接与聚合订阅；Shadowsocks 多路复用通过 `substore-smux.js` 转换，Any-Reality 与 NaiveProxy 由 `sing-box` 等支持对应协议的客户端直接使用。
- **双核心服务端**：
  - `sing-box`（主力核心）：负责 VLESS Vision + Reality、AnyTLS / Any-Reality、NaiveProxy、Hysteria2、TUICv5、Shadowsocks（含 SS2022 / ShadowTLS）、WS/gRPC TLS、裸 VLESS TCP、SOCKS5、Argo 隧道、分享链接与中转。
  - `Xray`（独立备用核心）：仅用于创建与维护两种 XHTTP 节点（VLESS XHTTP + TLS/H2 与 VLESS XHTTP + Reality），不扩展其他协议，中转不涉及 Xray。
- **共享 443 端口分流**：通过 HAProxy 按 SNI 复用 443 端口，将 Emby / Navidrome / 本机服务反代与 XHTTP TLS 转发给 Nginx，将 AnyTLS、NaiveProxy（TCP HTTP/2）转发给 sing-box，将默认 Reality 流量转发给 sing-box 或 Xray。
- **中转与端口转发**：基于 sing-box 实现落地节点导入、链式中转、规则集分流及端口转发（含域名定期解析刷新）。
- **独立反代部署**：`nginxproxy` 用于部署 Emby、Navidrome 音乐服（支持本机回环与远端源站，针对音频流、Range Seek 与 SSE 优化）与本机服务 HTTPS 反向代理，可独立运行，也可与 `sb` 共用 443 SNI 路由。

## 代码结构

### 顶层入口与辅助目录

| 路径 | 说明 |
| --- | --- |
| `proxyall` | 统一安装、更新与主入口脚本，负责拉取并校验受管文件，安装 `sb`、`nginxproxy` 与 `/usr/local/lib/proxyall/` |
| `sb.sh` | 节点与中转管理入口（安装为 `sb`），包含路径常量、模块加载、日志维护、交互菜单与命令分派 |
| `deploy.sh` | Nginx HTTPS 反代部署入口（安装为 `nginxproxy`），支持 Emby、本机服务与 Navidrome 音乐服反代 |
| `substore-smux.js` | Sub-Store 订阅处理脚本，用于转换 Shadowsocks 多路复用（`smux`）参数 |
| `tools/check_functions.py` | 静态检查工具，校验函数重复定义、模块清单一致性、库标记及入口引导段 |
| `tools/component_pins.py` | 校验并刷新 `proxyall` 中各受管文件的 SHA-256 哈希常量 |
| `tests/` | 自动化测试集（覆盖入口引导、事务、各协议、共享 443 路由、中转转发、证书、Navidrome 反代、安装升级与订阅转换） |
| `docs/maintenance-plan.md` | 后续重构与演进触发条件说明 |
| `archive/` | 独立历史脚本（如 `ssrust.sh`），非主线受管组件 |

### 功能库（`lib/`）

安装后统一位于 `/usr/local/lib/proxyall/`，`sb.sh` 启动时按 `SB_MODULES` 顺序加载核心与协议库，`relay.sh` 与 `parser.sh` 按需加载。

| 文件 | 职责 | 加载方 |
| --- | --- | --- |
| `lib/common.sh` | 配置写锁、输出、包安装、下载校验、IP/端口/进程工具、交互读取、acme.sh 版本固定 | `sb`、`nginxproxy` |
| `lib/sni_router.sh` | 共享 443 路由状态、HAProxy 配置渲染与失败恢复 | `sb`、`nginxproxy` |
| `lib/nft.sh` | nftables 独立表、端口跳跃与端口转发冲突检测 | `sb` |
| `lib/reality.sh` | Reality 目标扫描、探测、GreatFire 筛查、SNI 选择 | `sb` |
| `lib/sb_tx.sh` | 节点事务、原子修改、`clash.yaml` 节点读写、SNI 路由适配 | `sb` |
| `lib/sb_core.sh` | 服务管理、依赖与内核安装升级、配置初始化与 DNS、时间同步、卸载 | `sb` |
| `lib/sb_origin.sh` | 本机 Nginx HTTPS 源站、acme.sh 证书、自签证书 | `sb` |
| `lib/sb_nodes.sh` | 分享链接、查看、删除、改端口、编辑菜单、批量创建 | `sb` |
| `lib/sb_argo.sh` | Argo 隧道节点 | `sb` |
| `lib/sb_proto_vless.sh` | VLESS Vision Reality、裸 VLESS TCP | `sb` |
| `lib/sb_proto_anytls.sh` | AnyTLS、Any-Reality | `sb` |
| `lib/sb_proto_tls.sh` | VLESS WS TLS、VLESS gRPC TLS、Trojan WS TLS、NaiveProxy | `sb` |
| `lib/sb_proto_quic.sh` | Hysteria2、TUICv5 | `sb` |
| `lib/sb_proto_basic.sh` | Shadowsocks（含 SS2022、ShadowTLS）、SOCKS5 | `sb` |
| `lib/sb_proto_xhttp.sh` | Xray 备用核心与两种 XHTTP 节点 | `sb` |
| `lib/relay.sh` | sing-box 中转：落地 Token、中转导入、链路管理、端口转发、规则集分流 | `sb` 子 shell |
| `lib/parser.sh` | 分享链接转 sing-box 出站 JSON | 中转模块独立进程 |

### 运行时配置布局（`/usr/local/etc/sing-box/`）

| 文件 | 用途 |
| --- | --- |
| `config.json` | sing-box 主配置 |
| `relay.json` | sing-box 中转配置（与主配置合并加载） |
| `xray.json` | Xray 备用核心配置（XHTTP 节点） |
| `metadata.json` | 统一节点元数据 |
| `clash.yaml` | 内部节点管理与 Clash/mihomo 兼容配置 |
| `relay_links.json` | 中转链路元数据 |
| `relay_pf.json` | 端口转发元数据 |
