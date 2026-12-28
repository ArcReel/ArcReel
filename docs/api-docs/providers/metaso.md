# metaso

秘塔科技是赞助商，不在 `PROVIDER_REGISTRY` 里。[`lib/config/sponsors.py`](../../../lib/config/sponsors.py) 的赞助商预设预填一个普通自定义供应商：接口地址 `https://metaso.cn`，OpenAI 兼容模型发现经预设的 `discovery_base_url` 打到 `GET /api/minimax/v1/models`（裸域名下的 `/v1/models` 不存在）。赞助结束时删除预设条目即可，已保存的供应商和模型不受影响。

[API 参考](https://metaso.cn/minimax-h3/api-docs)覆盖视频与图片生成，与 MiniMax 官方 H3 v2 协议同构，但全部挂在其自有域名的 `/api/minimax` 子路径下。接口地址的主机名为 `metaso.cn` 时，模型发现和「按模型 ID 添加」先按模型名推断调用端点，再按预设改写端点，并把请求地址覆盖随模型一起保存：

- [视频生成](https://metaso.cn/minimax-h3/api-docs#h3-video-create)使用 `POST /api/minimax/v2/video_generation`，与官方 `minimax-h3` 声明式端点同一份请求结构（多模态 `content[]`、`task.status` 状态机）。预设把 `submit` 覆盖为 `/api/minimax/v2/video_generation`、`poll` 覆盖为 `/api/minimax/v2/query/video_generation/{{ task_id }}`。
- `MiniMax-H3` 按名字直接命中 `minimax-h3`；`seedance-2.0-mini / seedance-2.0-fast / seedance-2.0 / seedance-2.5` 与 `happywan` 按名字会推断到方舟 / 百炼端点，预设统一改写到 `minimax-h3`（秘塔用同一创建与查询接口承载这三族模型）。
- [图片生成](https://metaso.cn/minimax-h3/api-docs#image-create)（`MiniMax-H3-Image`）是异步 `image_generation` 任务协议，与内置 `minimax-h3-image` 的同步 `/images/generations` 请求不同构，预设不做改写；需要生图时在自定义供应商下自建调用端点。
