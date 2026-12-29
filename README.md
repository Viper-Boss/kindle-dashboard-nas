# Kindle Dashboard NAS

Kindle 数据屏、局域网代理、Telegram MTProto 和 WhatsApp 代理的一体化 NAS 项目。

- 数据屏：行情、账号用量与 Kindle 状态渲染，保留原始 JSON 和图片接口。
- 同一个管理后台：节点显示、独立策略组、切换、延迟测试、订阅更新、模式和活动连接管理。
- Mihomo 提供 HTTP、HTTPS CONNECT 和 SOCKS5 出站代理。
- Telegram MTProto 与 WhatsApp 聊天/媒体转发共用一个 Python 进程，不需要额外管理软件。
- WhatsApp 有独立节点选择组、运行状态与局域网/外网地址显示。
- 包含 Docker Compose、首次启动脚本、1Panel 防火墙脚本、迁移工具和网络集成测试。

## 开始使用

```bash
cp .env.example .env
sudo python3 scripts/bootstrap.py
# 编辑 .env 中的 NAS 地址等配置；管理员密码会自动生成
# 首次部署默认 DIRECT，可在后台配置自己的订阅

docker compose up -d --build
```

管理后台：`http://NAS地址:8787/admin`。用户名默认 `admin`，密码保存在本机 `.env`。

完整说明：[部署与维护](docs/DEPLOYMENT.md)。原始数据屏使用说明：[原始 README](docs/ORIGINAL-README.md)。第三方来源与许可：[THIRD_PARTY.md](THIRD_PARTY.md)。

## 目录

| 文件 | 用途 |
|---|---|
| `app.py` | 数据屏渲染、后台页面和配置保存 |
| `proxy_admin.py` | 代理控制 API、节点管理页面和 WhatsApp 状态 |
| `mtproto/mtprotoproxy.py` | Telegram MTProto 实现及共享事件循环入口 |
| `mtproto/whatsapp_proxy.py` | 固定目标 WhatsApp 聊天/媒体转发 |
| `proxy/config.example.yaml` | 不含订阅和密钥的 Mihomo 初始模板 |
| `scripts/` | 本地配置初始化、1Panel 防火墙配置 |
| `migration/` | 本地私密备份与迁移工具 |
| `tests/` | SOCKS5、双向转发、聊天头和资源清理的网络集成测试 |

仓库只保存实现和安全模板；实际 `.env`、订阅、密钥、数据、日志和私密备份不上传。首次启动脚本会在本地生成独立密钥，重复运行保留已有凭据。

## 安全维护

依赖审计、三个最终镜像的漏洞扫描与回归测试由 GitHub Actions 定期执行。安全构建方式见 [部署与维护](docs/DEPLOYMENT.md)，本次修复结果见 [安全修复记录](docs/SECURITY-2026-11-02.md)。

## 许可

本项目采用 [GNU AGPL-3.0](LICENSE)（SPDX: AGPL-3.0-only）。第三方实现保留各自原有许可，详见 THIRD_PARTY.md。

## 管理界面

运行概览集中显示三条代理线路、协议检测、磁盘空间、近七天流量和客户端排行。点击线路可切换到对应策略组，点击设备可查用量。手机使用折叠菜单。

[后台设计与浏览器验证](docs/ADMIN-DESIGN.md) · [流量统计、选路、备份和升级](docs/history-and-upgrades.md)

## 镜像中的 Pillow

针对 [CVE-2026-137940](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)，后台镜像在安装 Pillow 的同一层移除不使用的 ImageMath 封装及原生模块。两种架构都验证模块无法导入且能生成 Kindle 图片。直接用 pip 安装依赖的开发环境没有这项隔离。

`scripts/audit_runtime.py` 核对两份清单。只有 Pillow 13.0.0 的这一条公告在没有可用修复版本时显示警告。出现修复版本、报告不完整或出现其他漏洞时，审计将阻止发布。升级 Pillow 时应同步复查镜像处理和审计规则。
