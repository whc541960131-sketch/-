# 奢当家采集源码

- standalone/ 独立控制台，基于 https://github.com/icesysoar/ai-shadowbot ，包含 Vue 前端、手机采集、图片管理和产地标扫描。
- luxlist/A-0.5.18/ 与 luxlist/B-0.5.12/ 为两个采集端的部署源码节选，包含固定计划心跳补丁。仅做过模拟验证，未包含 ERP 服务端及安装器。

公开版已替换设备序列号和生产域名。使用前需自行配置授权环境、设备和服务地址。独立版需安装 requirements.txt 中的依赖，在 ai_shadowbot/frontend 下运行 npm ci 和 npm run build。原启动脚本中的路径依赖本地环境，请按实际安装位置调整。
