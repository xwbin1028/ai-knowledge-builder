"""
模型服务提供者.

职责: 统一对外暴露对话 视觉 向量与重排入口.
边界: 不负责业务编排, 模型配置统一来自 infra_config.
"""
from typing import Any

from app.infra.config.providers import infra_config
from app.shared.model.embedding_utils import generate_embeddings
from app.shared.model.lm_utils import get_llm_client
from app.shared.model.reranker_utils import get_reranker_model


class LLMProvider:
    """模型服务入口, 全局单例 llm_provider."""

    def chat(self, model: str | None = None, json_mode: bool = False):
        """
        获取对话模型客户端.

        Args:
            model: 模型名, 为空时用 lm_config.llm_model.
            json_mode: 是否开启 JSON 输出.

        Returns:
            ChatOpenAI: 对话客户端.
        """
        return get_llm_client(model=model, json_mode=json_mode)

    def vision_chat(self, model: str | None = None):
        """
        获取视觉模型客户端.

        Args:
            model: 视觉模型名, 为空时用 lm_config.vl_model.

        Returns:
            ChatOpenAI: 视觉客户端.
        """
        return get_llm_client(model=model or infra_config.llm.vl_model, json_mode=False)

    def embed_texts(self, texts: list[str]) -> dict[str, list[Any]]:
        """
        生成稠密与稀疏向量.

        模型单例与编码逻辑统一由 embedding_utils 提供.

        Args:
            texts: 待向量化文本.

        Returns:
            dict[str, list[Any]]: dense 为向量列表, sparse 为 token id 到权重的字典列表.

        Raises:
            ValueError: texts 不是非空字符串列表.
            RuntimeError: 模型加载或向量生成失败.
        """
        return generate_embeddings(texts)

    def reranker_compute_scores(self, question_answer_pair_list: list[list[str]]) -> list[float]:
        """
        用重排模型计算问答对分数.

        Args:
            question_answer_pair_list: 每个元素为 [问题, 答案].

        Returns:
            list[float]: 归一化后的分数列表.
        """
        if not question_answer_pair_list:
            return []
        reranker_model = get_reranker_model()
        scores = reranker_model.compute_score(question_answer_pair_list, normalize=True)
        if isinstance(scores, (int, float)) or not hasattr(scores, "__iter__"):
            return [float(scores)]
        return [float(s) for s in scores]

    def reranker_str_to_tokens_number(self, content: str) -> int:
        """
        计算字符串在重排模型分词器下的 token 数.

        Args:
            content: 待计算文本.

        Returns:
            int: token 数量.
        """
        reranker_model = get_reranker_model()
        token_ids_list: list = reranker_model.tokenizer.encode(content)
        return len(token_ids_list)


llm_provider = LLMProvider()
