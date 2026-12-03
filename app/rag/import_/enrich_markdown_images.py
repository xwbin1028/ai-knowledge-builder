"""
Markdown 图片增强服务.

职责: 扫描图片引用, 调视觉模型生成说明, 上传 MinIO 并替换正文地址.
边界: 不生成图片, 不改动正文其他内容; 图片说明失败直接抛出.
"""
import base64
import re
from mimetypes import guess_type
from pathlib import Path

from minio import Minio
from minio.deleteobjects import DeleteObject

from app.constants.file_constants import SUPPORTED_IMAGE_SUFFIXES
from app.constants.mineru_constants import IMAGE_CONTEXT_CHAR_LENGTH, MINERU_OUTPUT_ZIP_IMAGES_DIR
from app.constants.prompt_constants import PROMPT_IMAGE_SUMMARY
from app.infra.llm.providers import llm_provider
from app.infra.minio.minio_gateway import minio_gateway
from app.process.import_.agent.state import ImportGraphState
from app.shared.runtime.error_utils import business_error
from app.shared.runtime.load_prompt import load_prompt
from app.shared.runtime.logger import function_log, logger
from langchain_core.messages import HumanMessage
from langchain_core.output_parsers import StrOutputParser

# 图片引用: (图片名, 本地图片 Path, (上文, 下文))
ImageRef = tuple[str, Path, tuple[str, str]]

def _build_image_ref_pattern(image_name: str) -> str:
    """拼出匹配单张图片引用的正则, 前后加边界避免 a.png 命中 aa.png."""
    escaped_name = re.escape(image_name)
    return r"!\[.*?\]\([^)]*?(?<![\w.-])" + escaped_name + r"(?![\w.-])[^)]*?\)"


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
@function_log(func_name="增强 Markdown 图片", return_names=["state"])
def enrich_markdown_images(state: ImportGraphState) -> ImportGraphState:
    """
    Markdown 图片增强主入口.

    业务逻辑:
        1. 加载并校验 md, 定位图片目录
        2. 图片目录缺失或为空则跳过
        3. 收集图片引用, 无引用则跳过
        4. 调视觉模型生成图片说明
        5. 上传 MinIO 得到访问 URL
        6. 替换图片地址并保存新 md
        7. 回写 state 的 md_content 与 md_path

    Args:
        state: 图全局状态.

    Returns:
        ImportGraphState: 图片地址已替换, 或原样返回.

    Raises:
        ValueError: md_path 为空.
        FileNotFoundError: md 文件不存在.
    """
    task_id: str = str(state.get("task_id", ""))

    # 1. 加载并校验 md, 定位图片目录
    md_content, md_path_po, image_dir_po = load_markdown(state)

    # 2. 图片目录缺失或为空则跳过
    if image_dir_po is None or not any(image_dir_po.iterdir()):
        logger.info(f"[提示] task_id={task_id} | 无图片, 跳过增强 | md_path={md_path_po}")
        return state

    # 3. 收集图片引用, 无引用则跳过
    image_ref_list: list[ImageRef] = collect_image_refs(state, image_dir_po, md_content)
    if not image_ref_list:
        logger.info(f"[提示] task_id={task_id} | 正文未引用图片, 跳过增强 | md_path={md_path_po}")
        return state

    # 4. 调视觉模型生成图片说明
    image_desc_map: dict[str, str] = describe_images(state, image_ref_list, md_path_po.stem)

    # 5. 上传 MinIO 得到访问 URL
    image_url_map: dict[str, str] = upload_images_to_minio(state, image_ref_list, md_path_po.stem)
    if not image_url_map:
        logger.warning(f"[警告] task_id={task_id} | 图片全部上传失败, 保留原正文")
        return state

    # 6. 替换图片地址并保存新 md
    enriched_md_content: str = replace_image_refs(md_content, image_url_map, image_desc_map)
    enriched_md_path: str = save_enriched_md(enriched_md_content, md_path_po)

    # 7. 回写 state 的 md_content 与 md_path
    state["md_content"] = enriched_md_content
    state["md_path"] = enriched_md_path

    logger.info(
        f"[提示] task_id={task_id} | 图片增强完成 "
        f"| count={len(image_url_map)} | md_path={enriched_md_path}"
    )
    return state


# ---------------------------------------------------------------------------
# 读取与收集
# ---------------------------------------------------------------------------
@function_log(func_name="加载并校验 Markdown 数据",return_names=["md_content", "md_path_po", "image_dir_po"])
def load_markdown(state: ImportGraphState) -> tuple[str, Path, Path | None]:
    """
    加载并校验 Markdown, 定位图片目录.

    业务逻辑:
        1. 从 state 取 md_path 并校验非空
        2. 转 Path 并校验文件存在
        3. 读取正文并回写 state
        4. 定位图片目录, 不存在时返回 None

    副作用:
        回写 state["md_content"].

    Args:
        state: 图全局状态.

    Returns:
        tuple[str, Path, Path | None]: md 正文, md 文件, 图片目录; 无图片目录时为 None.

    Raises:
        ValueError: md_path 为空.
        FileNotFoundError: md 文件不存在.
    """
    # 1. 从 state 取 md_path 并校验非空
    task_id: str = str(state.get("task_id", ""))
    md_path: str = str(state.get("md_path") or "")
    if not md_path.strip():
        raise business_error(ValueError, task_id, "Markdown 路径为空", md_path=md_path)

    # 2. 转 Path 并校验文件存在
    md_path_po: Path = Path(md_path)
    if not md_path_po.is_file():
        raise business_error(FileNotFoundError, task_id, "Markdown 文件不存在", md_path=md_path_po)

    # 3. 读取正文并回写 state
    md_content: str = md_path_po.read_text(encoding="utf-8")
    state["md_content"] = md_content

    # 4. 定位图片目录, 不存在时返回 None
    image_dir_po: Path = md_path_po.parent / MINERU_OUTPUT_ZIP_IMAGES_DIR
    if not image_dir_po.is_dir():
        return md_content, md_path_po, None
    return md_content, md_path_po, image_dir_po


@function_log(func_name="收集 Markdown 图片引用", return_names=["image_ref_list"])
def collect_image_refs(state: ImportGraphState, image_dir_po: Path, md_content: str) -> list[ImageRef]:
    """
    收集图片目录中的引用及上下文.

    业务逻辑:
        1. 遍历图片目录
        2. 过滤非文件与不支持的后缀
        3. 在正文中匹配图片引用
        4. 截取上文与下文
        5. 组装 ImageRef 列表

    Args:
        state: 图全局状态.
        image_dir_po: 图片目录.
        md_content: Markdown 正文.

    Returns:
        list[ImageRef]: 图片名 Path 与上下文.
    """
    # 1. 遍历图片目录
    task_id: str = str(state.get("task_id", ""))
    image_ref_list: list[ImageRef] = []

    for image_path_po in image_dir_po.iterdir():
        # 2. 过滤非文件与不支持的后缀
        if not image_path_po.is_file():
            continue
        if image_path_po.suffix.lower() not in SUPPORTED_IMAGE_SUFFIXES:
            logger.debug(
                f"[调试] task_id={task_id} | 跳过不支持的后缀 | file={image_path_po}"
            )
            continue

        image_name: str = image_path_po.name

        # 3. 在正文中匹配图片引用
        image_ref_match = re.search(_build_image_ref_pattern(image_name), md_content)
        if image_ref_match is None:
            logger.debug(f"[调试] task_id={task_id} | 正文未引用该图片 | file={image_name}")
            continue

        # 4. 截取上文与下文
        ref_start: int = image_ref_match.start()
        ref_end: int = image_ref_match.end()
        left_context: str = md_content[
            max(ref_start - IMAGE_CONTEXT_CHAR_LENGTH, 0):ref_start
        ].strip()
        right_context: str = md_content[
            ref_end:min(ref_end + IMAGE_CONTEXT_CHAR_LENGTH, len(md_content))
        ].strip()

        # 5. 组装 ImageRef 列表
        image_ref_list.append((image_name, image_path_po, (left_context, right_context)))

    logger.info(f"[提示] task_id={task_id} | 图片引用收集完成 | count={len(image_ref_list)}")
    return image_ref_list


# ---------------------------------------------------------------------------
# 多模态描述
# ---------------------------------------------------------------------------
@function_log(func_name="调用视觉模型生成图片说明", return_names=["image_desc_map"])
def describe_images(state: ImportGraphState, image_ref_list: list[ImageRef], doc_stem: str, ) -> dict[str, str]:
    """
    调用视觉模型为图片生成文字说明.

    单张图片失败时异常向上抛出.

    业务逻辑:
        1. 取 task_id, 视觉配置由视觉客户端校验
        2. 遍历图片引用
        3. 渲染提示词并请求视觉模型
        4. 写入图片说明, 失败直接抛出
        5. 返回图片名到说明的映射

    Args:
        state: 图全局状态.
        image_ref_list: 收集到的图片引用.
        doc_stem: 当前 Markdown 文件名, 不含后缀.

    Returns:
        dict[str, str]: 图片名到说明的映射.

    Raises:
        ValueError: 视觉模型配置缺失.
    """
    # 1. 取 task_id
    task_id: str = str(state.get("task_id", ""))

    # 2. 遍历图片引用
    image_desc_map: dict[str, str] = {}
    for image_name, image_path_po, image_context in image_ref_list:
        # 3. 渲染提示词并请求视觉模型
        image_prompt: str = load_prompt(
            PROMPT_IMAGE_SUMMARY,
            file_name=doc_stem,
            image_context=image_context,
        )
        image_desc_map[image_name] = _request_image_description(image_name, image_path_po, image_prompt)
    # 5. 返回图片名到说明的映射; 全部成功才会走到这里
    logger.info(f"[提示] task_id={task_id} | 图片说明完成 | total={len(image_ref_list)}")
    return image_desc_map


def _request_image_description(image_name: str, image_path_po: Path, image_prompt: str) -> str:
    """
    请求视觉模型生成单张图片说明.

    业务逻辑:
        1. 获取图片类型
        2. 读取图片并转 base64
        3. 拼 data URI
        4. 组装多模态消息
        5. 获取视觉模型客户端
        6. 组装模型调用链
        7. 调用模型
        8. 返回图片说明

    Args:
        image_name: 图片文件名, 只用于错误信息.
        image_path_po: 本地图片文件.
        image_prompt: 已渲染的图片说明提示词.

    Returns:
        str: 图片说明.

    Raises:
        Exception: 视觉模型调用失败.
    """
    # 1. 获取图片类型
    image_mime_type: str = guess_type(image_name)[0] or "application/octet-stream"
    # 2. 读取图片并转base64数据
    image_base64: str = base64.b64encode(image_path_po.read_bytes()).decode("utf-8")
    # 3. 组装图片url的base64格式
    image_data_uri: str = f"data:{image_mime_type};base64,{image_base64}"
    # 4. 组装多模态消息: 第一项文本提示词, 第二项图片 data URI
    message = HumanMessage(
        content=[
            {"type": "text", "text": image_prompt},
            {
                "type": "image_url",
                "image_url": {"url": image_data_uri},
            },
        ]
    )
    # 5. 取视觉模型客户端
    vision_model = llm_provider.vision_chat()
    # 6. 模型 + 输出解析器组成调用链
    chains = vision_model | StrOutputParser()
    # 7. 调用模型
    summary: str = chains.invoke([message])
    # 8. 去掉首尾空白后返回
    return summary.strip()


# ---------------------------------------------------------------------------
# MinIO 上传
# ---------------------------------------------------------------------------
@function_log(func_name="上传图片到 MinIO", return_names=["image_url_map"])
def upload_images_to_minio(state: ImportGraphState, image_ref_list: list[ImageRef], doc_stem: str) -> dict[str, str]:
    """
    上传图片到 MinIO.

    业务逻辑:
        1. 取客户端并创建结果字典
        2. 查询并删除该文档旧图片
        3. 逐张上传, 单张失败跳过
        4. 生成访问地址并写入结果字典
        5. 返回图片名到 URL 的映射

    Args:
        state: 图全局状态.
        image_ref_list: 图片引用.
        doc_stem: 文档文件名, 不含后缀, 作为对象前缀.

    Returns:
        dict[str, str]: 图片名到访问 URL 的映射.

    Raises:
        Exception: 客户端获取、旧对象查询或删除失败.
    """
    # 1. 取客户端并创建结果字典
    task_id: str = str(state.get("task_id", ""))
    image_url_map: dict[str, str] = {}
    minio_client: Minio = minio_gateway.client

    # 2. 查询并删除该文档旧图片
    # prefix_for 已去掉开头 / 并补结尾 /, 避免误匹配同名前缀
    doc_image_prefix: str = minio_gateway.prefix_for(doc_stem)
    stored_object_list: list = list(
        minio_client.list_objects(
            bucket_name=minio_gateway.bucket_name,
            prefix=doc_image_prefix,
            recursive=True,
        )
    )
    if stored_object_list:
        delete_object_list = [DeleteObject(obj.object_name) for obj in stored_object_list]
        delete_error_iter = minio_client.remove_objects(
            bucket_name=minio_gateway.bucket_name,
            delete_object_list=delete_object_list,
        )
        # remove_objects 返回生成器, 必须循环才会真正触发删除
        for delete_error in delete_error_iter:
            logger.warning(
                f"[警告] task_id={task_id} | 旧图片删除失败 "
                f"| object={delete_error.name} | code={delete_error.code}"
            )

    # 3. 逐张上传, 单张失败跳过
    for image_name, image_path_po, _ in image_ref_list:
        try:
            # 4. 上传并生成访问地址
            # object_name 统一拼 图片前缀/文档名/图片名, 不会以 / 开头
            minio_client.fput_object(
                bucket_name=minio_gateway.bucket_name,
                object_name=minio_gateway.object_name(doc_stem, image_name),
                file_path=str(image_path_po),
                content_type=guess_type(image_name)[0] or "application/octet-stream",
            )
            image_url: str = minio_gateway.build_image_url(doc_stem, image_name)
            image_url_map[image_name] = image_url
            logger.debug(
                f"[调试] task_id={task_id} | 图片上传完成 "
                f"| image={image_name} | url={image_url}"
            )
        except Exception:
            logger.exception(
                f"[异常] task_id={task_id} | 图片上传失败, 跳过 "
                f"| image={image_name}"
            )
            continue

    # 5. 返回图片名到 URL 的映射
    logger.info(f"[提示] task_id={task_id} | 图片上传完成 | count={len(image_url_map)}")
    return image_url_map


# ---------------------------------------------------------------------------
# 正文替换与落盘
# ---------------------------------------------------------------------------
@function_log(func_name="替换 Markdown 图片地址", return_names=["md_content"])
def replace_image_refs(md_content: str, image_url_map: dict[str, str], image_desc_map: dict[str, str],) -> str:
    """
    把图片引用替换为 MinIO URL 与图片说明.

    业务逻辑:
        1. 循环 image_url_map 取图片名与网络地址
        2. 从 image_desc_map 取说明, 没有则用文件名
        3. 编译匹配该图片的正则
        4. 用 lambda 替换, 避免替换字符串被当成分组引用
        5. 返回新的 md_content

    Args:
        md_content: 原正文.
        image_url_map: 图片名到 URL.
        image_desc_map: 图片名到说明.

    Returns:
        str: 替换后的正文.
    """
    # 5.1 循环 image_url_map 取图片名与网络地址
    for image_name, image_url in image_url_map.items():
        # 5.2 从 image_desc_map 取说明, 没有则用文件名
        summary: str = image_desc_map.get(image_name) or image_name

        # 5.3 编译匹配该图片的正则
        # 复用 _build_image_ref_pattern, 内部已加图片名前后边界
        image_re = re.compile(_build_image_ref_pattern(image_name))

        # 5.4 用 lambda 替换:
        # f"![{summary}]({image_url})" 是普通字符串, 不是正则, 不需要额外加反斜杠
        # sub 的第一个参数如果直接传字符串, 反斜杠会被当成正则分组引用
        # lambda _: 替换串 的返回值不参与分组解析, 最安全
        md_content = image_re.sub(
            lambda _: f"![{summary}]({image_url})",
            md_content
        )

    # 5.5 返回新的 md_content
    return md_content


@function_log(func_name="保存增强后的 Markdown", return_names=["enriched_md_path"])
def save_enriched_md(enriched_md_content: str, md_path_po: Path) -> str:
    """
    保存增强后的 Markdown 副本, 不覆盖原文件.

    业务逻辑:
        1. 生成 _new.md 路径
        2. 写入正文
        3. 返回路径字符串

    副作用:
        写入 {原文件名}_new.md.

    Args:
        enriched_md_content: 增强后的正文.
        md_path_po: 原 md 路径.

    Returns:
        str: 新 md 路径.
    """
    # 1. 生成 _new.md 路径
    enriched_md_path_po: Path = md_path_po.with_name(
        f"{md_path_po.stem}_new{md_path_po.suffix}"
    )

    # 2. 写入正文
    enriched_md_path_po.write_text(enriched_md_content, encoding="utf-8")

    # 3. 返回路径字符串
    return str(enriched_md_path_po)
