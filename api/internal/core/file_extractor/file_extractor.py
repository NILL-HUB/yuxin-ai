import os
import tempfile
from pathlib import Path
from injector import inject
from dataclasses import dataclass
from internal.core.ports.storage_port import ObjectStoragePort
from internal.model import UploadFile
from typing import Union
from langchain_core.documents import Document as LCDocument
from langchain_community.document_loaders import (
    PyPDFLoader,
    UnstructuredExcelLoader,
    UnstructuredHTMLLoader,
    UnstructuredCSVLoader,
    UnstructuredPowerPointLoader,
    UnstructuredXMLLoader,
    UnstructuredFileLoader,
    UnstructuredWordDocumentLoader,
    TextLoader
)
@inject
@dataclass
class FileExtractor:
    """文件提取器 用于将远程文件 upload_file记录加载成LangChain对应的文档或字符串"""
    cos_service: ObjectStoragePort

    def load(self,
             upload_file: UploadFile,
             return_text: bool = False,
             is_unstructured: bool = False
    ) -> Union[list[LCDocument], str]:
        """加载传入的upload_file记录 返回LangChain文档列表或者字符串"""
        # 1.创建一个临时的文件夹
        with tempfile.TemporaryDirectory() as temp_dir:
            # 2.构建一个临时文件路径
            file_path = os.path.join(temp_dir, os.path.basename(upload_file.key))

            # 3.将对象存储中的文件下载到本地
            self.cos_service.download_file(upload_file.key, file_path)

            # 4.从指定的路径中去加载文件
            return self.load_from_file(file_path, return_text, is_unstructured)

    @classmethod
    def load_from_file(cls,
                       file_path: str,
                       return_text: bool = False,
                       is_unstructured: bool = True
    ) -> Union[list[LCDocument], str]:
        """从本地文件中加载数据 返回LangChain文档列表或者字符串"""
        # 1.获取文件的拓展名
        delimiter = "\n\n"
        file_extension = Path(file_path).suffix.lower()

        # 2.根据不同的文件拓展名去加载不同的文件加载器
        if file_extension in [".xlsx", ".xls"]:
            loader = UnstructuredExcelLoader(file_path)
        elif file_extension == ".pdf":
            # 轻量文本抽取（pypdf，依赖已内置）：知识库检索需要的是正文文本。
            # 不用 UnstructuredPDFLoader：unstructured 0.17.2 的 partition/pdf.py
            # **模块级**强依赖 unstructured-inference（torch/onnx/CUDA 全家桶，
            # 实测 site-packages 膨胀至 7.4GB 且仍缺 libGL 系统库），
            # 单机 4C4G 部署不可接受；PDF 正文抽取用 pypdf 即可满足检索与文档理解。
            loader = PyPDFLoader(file_path)
        elif file_extension in [".md", ".markdown"]:
            # Markdown 直接读取 UTF-8 原文：UnstructuredMarkdownLoader 会把文档
            # 拆成元素再拼接，标题、表格管道符、代码围栏与语言标记全部丢失，
            # 分段内容被拍平成一行。知识库要求保留原始结构，供前端按 Markdown 渲染。
            return cls._load_markdown_raw(file_path, return_text)
        elif file_extension in [".htm", ".html"]:
            loader = UnstructuredHTMLLoader(file_path)
        elif file_extension == ".csv":
            loader = UnstructuredCSVLoader(file_path)
        elif file_extension in [".ppt", ".pptx"]:
            loader = UnstructuredPowerPointLoader(file_path)
        elif file_extension in [".doc", ".docx"]:
            loader = UnstructuredWordDocumentLoader(file_path)
        elif file_extension == ".xml":
            loader = UnstructuredXMLLoader(file_path)
        else:
            loader = UnstructuredFileLoader(file_path) if is_unstructured else TextLoader(file_path)

        # 3.返回加载的文档列表或者文本
        return delimiter.join([document.page_content for document in loader.load()]) if return_text else loader.load()

    @staticmethod
    def _load_markdown_raw(file_path: str, return_text: bool) -> Union[list[LCDocument], str]:
        """读取 Markdown 原文，不做任何元素拼接，保留标题/表格/围栏/列表/链接。

        编码优先 UTF-8（含 BOM）；非 UTF-8 的历史文件回退到 TextLoader 自动探测，
        仍然是一整段原文，不会退化成 Unstructured 的元素拼接。
        """
        try:
            with open(file_path, "r", encoding="utf-8-sig") as file:
                text = file.read()
        except UnicodeDecodeError:
            text = TextLoader(file_path).load()[0].page_content

        # 统一换行符，避免 \r\n 干扰后续围栏/表格切分
        text = text.replace("\r\n", "\n").replace("\r", "\n")

        if return_text:
            return text

        return [
            LCDocument(
                page_content=text,
                metadata={
                    "source": file_path,
                    "file_extension": Path(file_path).suffix.lower(),
                },
            ),
        ]
