# ra2ini/__init__.py
"""
ra2ini - 一个专为《红色警戒2》INI格式设计的，健壮且灵活的Python解析库。

该库旨在优雅地处理 RA2/YR 及其 Mod 中常见的非标准 INI 格式，包括：
- 节继承 ([Derived]:[Base])
- 注册表键 (+=Value)
- #include 指令 (具有灵活的策略控制)
- 宽松的空格和注释处理

使用示例:
    from ra2ini import INI

    # 从文件加载
    ini = INI.from_file("rulesmd.ini")

    # 访问节和键 (像字典一样)
    rhino_tank_section = ini["HTNK"]
    rhino_armor = rhino_tank_section["Armor"]

    # 值对象包含元数据
    print(f"犀牛坦克护甲: {rhino_armor.data}")
    print(f"来源文件: {rhino_armor.source}")

    # 处理注册表
    superweapons = ini["SuperWeaponTypes"].registration_list
    for sw in superweapons:
        print(f"超级武器: {sw.data}")
"""
import collections
import io
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import IO, Optional, Union, cast, List, Dict, Set, Tuple

# 定义模块的公共 API
__all__ = ["INI", "Section", "Value", "LoadConfig", "IncludePolicy"]


@dataclass(frozen=True)
class Value:
    """
    代表一个 INI 值及其元数据。
    这是一个不可变的数据类，以确保解析后的数据不会被意外修改。
    """
    data: str  # 实际的字符串值
    comment: Optional[str] = None  # 值后面的行内注释
    source: Optional[str] = None  # 定义此值的文件名
    is_inherited: bool = False  # 标记此值是否从父节继承而来

    def __str__(self) -> str:
        """返回值的字符串表示形式，方便直接使用。"""
        return self.data

    def __repr__(self) -> str:
        """提供一个清晰的调试表示形式。"""
        parts = [f"data='{self.data}'"]
        if self.is_inherited:
            parts.append("inherited=True")
        if self.source:
            parts.append(f"source='{self.source}'")
        return f"Value({', '.join(parts)})"


class Section(collections.UserDict):
    """
    代表一个 INI 节，其行为类似字典。
    它的键是 str，值是 Value 对象。
    """
    def __init__(self, name: str, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name: str = name
        self.comment: Optional[str] = None
        self.source: Optional[str] = None
        self.parents: List[str] = []  # 记录继承链，例如 [Parent, GrandParent, ...]
        self._plus_key_counter: int = 0  # 用于为 '+' 键生成内部唯一标识

    @property
    def registration_list(self) -> List[Value]:
        """
        专为注册表节（使用 `+=`）设计。
        按原始 INI 文件中的顺序返回所有值的列表，保留了用户关心的“索引”。
        """
        # Python 3.7+ 的字典保证了插入顺序，所以直接返回值列表即可。
        return list(self.data.values())

    def __bool__(self) -> bool:
        """
        暂时不知道为什么section无法if section:这样判空,所以先这样处理下
        """
        return True

    def __repr__(self) -> str:
        parent_info = f" inherits from {self.parents}" if self.parents else ""
        return f"<Section [{self.name}] with {len(self)} keys{parent_info}>"


class IncludePolicy(Enum):
    """控制 `#include` 指令如何被处理。"""
    DISALLOW = 0    # 忽略所有 #include 指令
    RELATIVE = 1    # (默认) 允许从当前文件所在目录进行相对路径 #include
    RESTRICTED = 2  # 只允许从 LoadConfig.search_paths 中指定的目录 #include


@dataclass
class LoadConfig:
    """INI 解析器的加载配置。"""
    policy: IncludePolicy = IncludePolicy.RELATIVE
    # 用于 RESTRICTED 策略的搜索路径列表
    search_paths: List[Path] = field(default_factory=list)
    # 预加载的内容，用于覆盖或提供内存中的 include 文件。键是文件名，值是文件内容。
    preloaded_content: Dict[str, str] = field(default_factory=dict)
    # 尝试的文件编码列表，按顺序尝试。
    encodings: List[str] = field(default_factory=lambda: ['utf-8-sig', 'gbk', 'latin-1'])


class INI(collections.UserDict):
    """
    代表一个或多个解析后的 INI 文件集合，其行为类似字典。
    它的键是节名 (str)，值是 Section 对象。
    """

    # 正则表达式预编译，提高性能
    _RE_SECTION = re.compile(r'^\s*\[\s*([^\]:]+)\s*(?::\s*([^\]]+)\s*)?\]\s*(?:;\s*(.*))?$')
    _RE_KEY_VALUE = re.compile(r'^\s*([^=;]+?)\s*=\s*(.*?)\s*(?:;\s*(.*))?$')
    _RE_INCLUDE = re.compile(r'^\s*#include\s+(.*)', re.IGNORECASE)

    def __init__(self):
        super().__init__()
        self._sources_loaded: Dict[str, Path] = {}  # 存储已加载文件的绝对路径字符串，防止循环 include
        self._include_queue: List[Tuple[str, Path]] = [] # (要包含的文件名, 相对于哪个目录)

    @classmethod
    def from_file(cls, path: Union[str, Path], config: Optional[LoadConfig] = None) -> "INI":
        """
        【工厂方法】从单个文件加载并解析 INI 内容，会自动处理 #include 指令。
        """
        ini = cls()
        config = config if config is not None else LoadConfig()
        file_path = Path(path).resolve()

        if not file_path.exists():
            raise FileNotFoundError(f"INI 文件未找到: {file_path}")

        ini._load_and_parse(file_path, config)
        return ini

    @classmethod
    def from_string(cls, content: str, origin_name: str = "<string>", config: Optional[LoadConfig] = None) -> "INI":
        """
        【工厂方法】从字符串加载并解析 INI 内容。
        """
        ini = cls()
        config = config if config is not None else LoadConfig()
        stream = io.StringIO(content)
        # 对于字符串输入，基础路径设为当前工作目录
        base_path = Path.cwd()
        ini._sources_loaded[origin_name] = base_path # 记录源
        ini._parse_stream(stream, origin_name, base_path, config)
        return ini

    def _load_and_parse(self, file_path: Path, config: LoadConfig):
        """加载单个文件并解析其内容，支持递归。"""
        abs_path_str = str(file_path)
        if abs_path_str in self._sources_loaded:
            return # 防止循环 include

        # 健壮地读取文件内容
        content_str = None
        for encoding in config.encodings:
            try:
                with open(file_path, 'r', encoding=encoding) as f:
                    content_str = f.read()
                break
            except (UnicodeDecodeError, UnicodeError):
                continue
        
        if content_str is None:
            print(f"警告: 无法使用任何指定编码解码文件，已跳过: {file_path}")
            return

        # 记录已加载，并开始解析
        self._sources_loaded[abs_path_str] = file_path.parent
        stream = io.StringIO(content_str)
        self._parse_stream(stream, file_path.name, file_path.parent, config)

    def _parse_stream(self, stream: IO[str], source_name: str, base_path: Path, config: LoadConfig):
        """
        核心解析逻辑，逐行处理输入流，并能实时处理 #include。
        """
        current_section: Optional[Section] = None

        for line in stream:
            stripped_line = line.strip()

            if not stripped_line or stripped_line.startswith(';'):
                continue

            # 检查是否为节头部
            section_match = self._RE_SECTION.match(stripped_line)
            if section_match:
                section_name, parent_name, comment = section_match.groups()
                section_name = section_name.strip()
                
                # 将 [#include] 视为一个特殊情况，而不是一个普通的节
                if section_name.lower() == '#include':
                    current_section = None # 进入 #include 模式，后续的 KV 对将被特殊处理
                    continue # 继续下一行，处理 #include 内部的条目

                # 如果是普通节，则正常处理
                current_section = self._process_section_header(
                    section_name, parent_name.strip() if parent_name else None,
                    comment.strip() if comment else None, source_name
                )
                continue

            # 检查是否为键值对
            kv_match = self._RE_KEY_VALUE.match(line)
            if kv_match:
                key, value_str, comment = kv_match.groups()
                key = key.strip()

                if current_section is None: # 这意味着我们正处于 [#include] 节内部
                    if config.policy != IncludePolicy.DISALLOW:
                        self._resolve_and_load_include(value_str.strip(), base_path, config)
                    continue # 处理完 include 条目后，继续下一行

                # 如果是普通节的键值对
                if current_section:
                    self._process_key_value(
                        current_section, key, value_str.strip(),
                        comment.strip() if comment else None, source_name
                    )
                    continue

    def _process_section_header(self, name: str, parent_name: Optional[str], comment: Optional[str], source: str) -> Section:
        """处理节头部，包括继承逻辑。"""
        if name in self.data:
            # 如果节已存在，直接获取该节的实例，以便后续补充内容。
            section = self.data[name]
            
            # 可选：如果现有的节没有注释，而新的定义有，则更新注释。
            if not section.comment and comment:
                section.comment = comment
        else:
            # 如果节不存在，则创建一个全新的 Section 实例。
            section = Section(name)
            section.comment = comment
            section.source = source  # 记录节的首次定义来源
            self.data[name] = section

        # 处理继承
        if parent_name and not section.parents and not section.data:
            if parent_name in self.data:
                parent_section = self.data[parent_name]
                # 深度复制父节的所有键值对，并将它们标记为 "继承"
                for key, value in parent_section.items():
                    section[key] = Value(
                        data=value.data,
                        comment=value.comment,
                        source=value.source,
                        is_inherited=True
                    )
                # 记录完整的继承链
                section.parents = [parent_name] + parent_section.parents
            else:
                print(f"警告: 在 '{source}' 中，节 '[{name}]' 尝试继承一个尚未定义的节 '[{parent_name}]'。")
        return section

    def _process_key_value(self, section: Section, key: str, value_str: str, comment: Optional[str], source: str):
        """处理键值对，包括 `+=` 注册表逻辑。"""
        final_key = key
        # 处理注册表键 '+'
        if key == '+':
            final_key = f"__plus_{section._plus_key_counter}"
            section._plus_key_counter += 1

        value_obj = Value(data=value_str, comment=comment, source=source)
        section[final_key] = value_obj

    def _resolve_and_load_include(self, include_name: str, base_path: Path, config: LoadConfig):
        """
        根据策略解析 #include 路径并立即加载。
        """
        # 1. 检查预加载内容
        if include_name in config.preloaded_content:
            # 使用 origin_name=include_name 以便 sources_loaded 能正确去重
            included_ini = INI.from_string(
                config.preloaded_content[include_name], 
                origin_name=include_name, 
                config=config
            )
            self.data.update(included_ini.data)
            return

        # 2. 根据策略解析文件路径
        resolved_path: Optional[Path] = None
        if config.policy == IncludePolicy.RELATIVE:
            test_path = (base_path / include_name).resolve()
            if test_path.exists():
                resolved_path = test_path
        elif config.policy == IncludePolicy.RESTRICTED:
            for search_path in config.search_paths:
                test_path = (search_path / include_name).resolve()
                if test_path.exists():
                    resolved_path = test_path
                    break

        # 3. 如果找到文件，则递归加载
        if resolved_path:
            # 递归调用核心加载方法
            self._load_and_parse(resolved_path, config)
        else:
            print(f"警告: 在路径 {base_path} (及搜索路径) 中找不到 #include 文件: {include_name}")