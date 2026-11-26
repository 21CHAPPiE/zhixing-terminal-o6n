"""
Claude/DeepSeek chat wrapper.
"""

import logging
import os
from contextlib import contextmanager
from typing import Dict, List, Optional, Tuple

import httpx
from anthropic import Anthropic, AuthenticationError


logger = logging.getLogger(__name__)


class ClaudeChat:
    """Manage chat requests for Claude or DeepSeek."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        provider: str = "claude",
    ):
        """
        初始化ClaudeChat实例。

        Args:
            api_key: API密钥，如果未提供则从环境变量读取
            base_url: API基础URL，如果未提供则从环境变量读取
            model: 模型名称，如果未提供则从环境变量读取或使用默认值
            provider: 服务提供商，支持"claude"或"deepseek"，默认为"claude"

        Raises:
            ValueError: 当未提供有效的API密钥时抛出
        """
        self.provider = provider.lower()
        env_api_key = "DEEPSEEK_AUTH_TOKEN" if self.provider == "deepseek" else "ANTHROPIC_AUTH_TOKEN"
        env_base_url = "DEEPSEEK_BASE_URL" if self.provider == "deepseek" else "ANTHROPIC_BASE_URL"
        env_model = "DEEPSEEK_MODEL" if self.provider == "deepseek" else "CLAUDE_MODEL"
        default_model = "deepseek-v4-flash" if self.provider == "deepseek" else "claude-opus-4-6"

        self.api_key = (api_key or os.getenv(env_api_key) or "").strip()
        if not self.api_key:
            raise ValueError(f"Missing required API key: {env_api_key}")

        self.base_url = (base_url or os.getenv(env_base_url) or "").strip() or None
        if self.provider == "deepseek":
            self.model = (model or os.getenv(env_model, default_model) or default_model).strip()
        else:
            self.model = (
                model
                or os.getenv(env_model)
                or os.getenv("ANTHROPIC_MODEL", default_model)
                or default_model
            ).strip()

        self.http_client: Optional[httpx.Client] = None
        self.client = self._build_client()
        self.conversation_history: List[Dict[str, str]] = []
        self.last_error: Optional[str] = None
        self.system_prompt = (
            "你是一个智能语音助手 通过语音与用户交互\n"
            "回答要简洁自然 适合语音播报\n"
            "不要使用复杂格式和特殊符号\n"
            "除非用户要求详细解释 否则回答控制在五十字以内"
        )

    def chat(self, user_message: str, max_tokens: int = 200) -> Optional[str]:
        """
        发送用户消息并获取AI回复。

        Args:
            user_message: 用户输入的消息文本
            max_tokens: 生成回复的最大token数，默认为200

        Returns:
            Optional[str]: AI的回复文本，如果发生错误则返回None
        """
        self.last_error = None
        try:
            self.conversation_history.append({"role": "user", "content": user_message})

            logger.info(
                "Calling %s API. model=%s base_url=%s",
                self._get_provider_name(),
                self.model,
                self.base_url,
            )

            response = self._request_message(self.conversation_history, max_tokens=max_tokens)
            assistant_message = self._extract_text_response(response)

            self.conversation_history.append({"role": "assistant", "content": assistant_message})
            if len(self.conversation_history) > 20:
                self.conversation_history = self.conversation_history[-20:]

            return assistant_message
        except AuthenticationError as error:
            self._rollback_last_user_message()
            self.last_error = self._format_auth_error(error)
            self._log_auth_error(error)
            return None
        except Exception as error:
            self._rollback_last_user_message()
            self.last_error = self._format_request_error(error)
            self._log_request_error(error)
            return None

    def test_connection(self, max_tokens: int = 16) -> Tuple[bool, str]:
        """
        测试API连接是否正常。

        Args:
            max_tokens: 测试请求的最大token数，默认为16

        Returns:
            Tuple[bool, str]: 包含两个元素的元组：
                - bool: 连接是否成功
                - str: 成功消息或错误描述
        """
        self.last_error = None
        try:
            response = self._request_message(
                [{"role": "user", "content": "ping"}],
                max_tokens=max_tokens,
            )
            self._extract_text_response(response)
            return True, f"{self._get_provider_name()} API 连接成功"
        except AuthenticationError as error:
            self.last_error = self._format_auth_error(error)
            self._log_auth_error(error)
            return False, self.last_error
        except Exception as error:
            self.last_error = self._format_request_error(error)
            self._log_request_error(error)
            return False, self.last_error

    def clear_history(self):
        """
        清空对话历史记录。
        """
        self.conversation_history = []

    def get_history(self) -> List[Dict[str, str]]:
        """
        获取对话历史记录的副本。

        Returns:
            List[Dict[str, str]]: 对话历史记录列表，每个元素为包含"role"和"content"的字典
        """
        return self.conversation_history.copy()

    def get_last_error(self) -> Optional[str]:
        """
        获取最近一次错误的描述信息。

        Returns:
            Optional[str]: 错误描述字符串，如果没有错误则返回None
        """
        return self.last_error

    def _build_client(self) -> Anthropic:
        if self.provider == "deepseek":
            self.http_client = httpx.Client(trust_env=False)
            with self._without_env("ANTHROPIC_AUTH_TOKEN"):
                if self.base_url:
                    return Anthropic(
                        api_key=self.api_key,
                        base_url=self.base_url,
                        http_client=self.http_client,
                    )
                return Anthropic(
                    api_key=self.api_key,
                    http_client=self.http_client,
                )

        if self.base_url:
            return Anthropic(api_key=self.api_key, base_url=self.base_url)
        return Anthropic(api_key=self.api_key)

    @contextmanager
    def _without_env(self, key: str):
        had_value = key in os.environ
        previous = os.environ.pop(key, None)
        try:
            yield
        finally:
            if had_value and previous is not None:
                os.environ[key] = previous

    def _get_provider_name(self) -> str:
        return "DeepSeek" if self.provider == "deepseek" else "Claude"

    def _get_token_name(self) -> str:
        return "DeepSeek Token" if self.provider == "deepseek" else "Claude Token"

    def _request_message(self, messages: List[Dict[str, str]], max_tokens: int):
        return self.client.messages.create(
            model=self.model,
            max_tokens=max_tokens,
            system=self.system_prompt,
            messages=messages,
        )

    def _extract_text_response(self, response) -> str:
        text_blocks = []
        block_types = []

        for block in getattr(response, "content", []):
            block_type = getattr(block, "type", type(block).__name__)
            block_types.append(str(block_type))
            block_text = getattr(block, "text", None)
            if isinstance(block_text, str) and block_text.strip():
                text_blocks.append(block_text.strip())

        if not text_blocks:
            raise ValueError(f"No text content returned from API response. content blocks: {block_types}")

        return "\n".join(text_blocks)

    def _rollback_last_user_message(self):
        if self.conversation_history and self.conversation_history[-1].get("role") == "user":
            self.conversation_history.pop()

    def _format_auth_error(self, error: AuthenticationError) -> str:
        error_text = str(error).lower()
        if "expired" in error_text:
            detail = f"{self._get_token_name()} 已过期"
        elif "invalid" in error_text or "authentication fails" in error_text:
            detail = f"{self._get_token_name()} 无效"
        else:
            detail = f"{self._get_token_name()} 认证失败"
        return f"{self._get_provider_name()} 认证失败：{detail}，请在 API 配置页面更新后重试。"

    def _format_request_error(self, error: Exception) -> str:
        return f"{self._get_provider_name()} 请求失败：{type(error).__name__} - {error}"

    def _log_auth_error(self, error: AuthenticationError):
        logger.warning(
            "%s API authentication failed. model=%s base_url=%s detail=%s",
            self._get_provider_name(),
            self.model,
            self.base_url,
            error,
        )

    def _log_request_error(self, error: Exception):
        logger.exception(
            "%s API request failed. model=%s base_url=%s",
            self._get_provider_name(),
            self.model,
            self.base_url,
            exc_info=error,
        )
