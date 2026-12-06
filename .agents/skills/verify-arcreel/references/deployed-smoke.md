# 部署实例冒烟

- **目标 commit**：取批次中最后一个触发 `docker-edge` 构建的合并 commit；没有合并触发镜像构建时跳过冒烟，待部署验证项转为无法验证。
- **地址与凭据**：从 `~/.config/arcreel-qa/env` 读取 `ARCREEL_QA_URL`、`ARCREEL_QA_USERNAME`、`ARCREEL_QA_PASSWORD`。
- **就绪核对**：轮询 `/health`，待返回的构建 commit 等于目标 commit 后开始；环境文件缺失或 60 分钟内未就绪时，全部冒烟项记为无法验证（环境故障）。
- **操作约束**：新建项目以 `batch-id` 开头命名；全局设置保持原样，需要改全局设置的项记为无法验证。真实生成每项只做一次，选最便宜的模型与最小规格，失败不重试；累计费用以授权预算为上限。
