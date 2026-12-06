# dashscope-chat

- 协议：[阿里云百炼兼容 OpenAI 文本生成 API](https://help.aliyun.com/zh/model-studio/qwen-api-reference/)（支持 `enable_thinking` 与 `reasoning_effort`）
- 计费：[模型价格](https://help.aliyun.com/zh/model-studio/model-pricing)
- 代码：`lib/custom_provider/endpoints.py::ENDPOINT_REGISTRY["dashscope-chat"]`、`lib/backends/text_backends/openai.py::OpenAITextBackend`、`lib/backends/text_backends/reasoning.py`
