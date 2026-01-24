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
    line_number: int = -1  # 值在源文件中的行号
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
    _RE_SECTION = re.compile(r'^\[([^\]]+)\](?::\[([^\]]+)\])?(?:\s*;\s*(.*))?$')
    _RE_KEY_VALUE = re.compile(r'^\s*([^=;]+?)\s*=\s*(.*?)\s*(?:;\s*(.*))?$')

    def __init__(self):
        super().__init__()
        self._sources_loaded: Set[str] = set()  # 存储已加载文件的绝对路径字符串，防止循环 include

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

        ini._load_file(file_path, config)
        return ini

    @classmethod
    def from_string(cls, content: str, origin_name: str = "<string>", config: Optional[LoadConfig] = None) -> "INI":
        """
        【工厂方法】从字符串加载并解析 INI 内容。
        """
        ini = cls()
        config = config if config is not None else LoadConfig()

        # 对于字符串输入，基础路径设为当前工作目录
        base_path = Path.cwd()

        # 标记为已加载以防止与同名文件冲突
        ini._sources_loaded.add(origin_name)

        stream = io.StringIO(content)
        ini._parse_stream(stream, origin_name, base_path, config)
        ini._process_includes(base_path, config)
        return ini

    def _load_file(self, file_path: Path, config: LoadConfig):
        """加载单个文件，解析其内容，并处理其 #include 指令。"""
        abs_path_str = str(file_path)
        if abs_path_str in self._sources_loaded:
            return  # 防止循环 include

        # 健壮地读取文件内容
        content_str = None
        for encoding in config.encodings:
            try:
                content_str = file_path.read_text(encoding=encoding)
                break
            except (UnicodeDecodeError, UnicodeError, OSError):
                continue

        if content_str is None:
            print(f"警告: 无法使用任何指定编码解码文件，已跳过: {file_path}")
            return

        # 记录已加载，并开始解析
        self._sources_loaded.add(abs_path_str)
        stream = io.StringIO(content_str)
        self._parse_stream(stream, file_path.name, file_path.parent, config)
        self._process_includes(file_path.parent, config)


    def _parse_stream(self, stream: IO[str], source_name: str, base_path: Path, config: LoadConfig):
        """
        核心解析逻辑，逐行处理输入流。
        此阶段不处理 #include，仅将其作为普通节记录。
        """
        current_section: Optional[Section] = None
        line_number = 0

        for line in stream:
            line_number += 1
            stripped_line = line.strip()

            if not stripped_line or stripped_line.startswith(';'):
                continue

            # 检查是否为节头部
            section_match = self._RE_SECTION.match(stripped_line)
            if section_match:
                section_name, parent_name, comment = section_match.groups()

                current_section = self._process_section_header(
                    section_name.strip(),
                    parent_name.strip() if parent_name else None,
                    comment.strip() if comment else None,
                    source_name
                )
                continue

            # 检查是否为键值对
            kv_match = self._RE_KEY_VALUE.match(line) # 使用原始 line 以正确捕获注释
            if kv_match:
                if current_section:
                    key, value_str, comment = kv_match.groups()
                    self._process_key_value(
                        current_section, key.strip(), value_str.strip(),
                        comment.strip() if comment else None, source_name, line_number
                    )
                else:
                    # 忽略在任何节之外的键值对
                    pass

    def _process_section_header(self, name: str, parent_name: Optional[str], comment: Optional[str], source: str) -> Section:
        """处理节头部，包括继承逻辑。"""
        if name in self.data:
            section = self.data[name]
            if not section.comment and comment:
                section.comment = comment
        else:
            section = Section(name)
            section.comment = comment
            section.source = source
            self.data[name] = section

        if parent_name and parent_name not in section.parents:
            if parent_name in self.data:
                parent_section = self.data[parent_name]
                inherited_data = {
                    key: Value(
                        data=value.data,
                        comment=value.comment,
                        source=value.source,
                        line_number=value.line_number,
                        is_inherited=True
                    )
                    for key, value in parent_section.items()
                }
                section.data = {**inherited_data, **section.data}
                section.parents = [parent_name] + parent_section.parents
            else:
                print(f"警告: 在 '{source}' 中，节 '[{name}]' 尝试继承一个尚未定义的节 '[{parent_name}]'。")

        return section

    def _process_key_value(self, section: Section, key: str, value_str: str, comment: Optional[str], source: str, line_number: int):
        """处理键值对，包括 `+=` 注册表逻辑。"""
        final_key = key
        if key == '+':
            final_key = f"__plus_{section._plus_key_counter}"
            section._plus_key_counter += 1

        value_obj = Value(
            data=value_str,
            comment=comment,
            source=source,
            line_number=line_number
        )
        section[final_key] = value_obj

    def _process_includes(self, base_path: Path, config: LoadConfig):
        """在文件解析后，按顺序处理 #include 指令。"""
        if config.policy == IncludePolicy.DISALLOW or "#include" not in self.data:
            return

        include_section = self.data["#include"]

        # 根据行号对 include 条目进行排序，确保加载顺序正确
        # item[0] is key (filename), item[1] is Value object
        sorted_includes = sorted(include_section.items(), key=lambda item: item[1].line_number)

        # 处理后移除 [#include] 节，它对用户是透明的
        del self.data["#include"]

        for _, include_name in sorted_includes:
            self._resolve_and_load_include(str(include_name), base_path, config)

    def _resolve_and_load_include(self, include_name: str, base_path: Path, config: LoadConfig):
        """根据策略解析 #include 路径并加载文件。"""
        # 1. 检查预加载内容
        if include_name in config.preloaded_content:
            # 创建一个新的 INI 实例来解析预加载内容，然后合并
            # 这是为了确保被包含的内容也能正确处理它自己的 includes
            included_ini = INI.from_string(
                config.preloaded_content[include_name],
                origin_name=include_name,
                config=config
            )
            # 合并数据，需要精细处理节的合并
            for sec_name, sec_obj in included_ini.items():
                if sec_name not in self.data:
                    self.data[sec_name] = sec_obj
                else:
                    self.data[sec_name].data.update(sec_obj.data)
            return

        # 2. 根据策略解析文件路径
        resolved_path: Optional[Path] = None
        if config.policy == IncludePolicy.RELATIVE:
            test_path = (base_path / include_name).resolve()
            if test_path.is_file():
                resolved_path = test_path
        elif config.policy == IncludePolicy.RESTRICTED:
            for search_path in config.search_paths:
                test_path = (search_path / include_name).resolve()
                if test_path.is_file():
                    resolved_path = test_path
                    break

        # 3. 如果找到文件，则递归加载
        if resolved_path:
            self._load_file(resolved_path, config)
        else:
            print(f"警告: 在路径 {base_path} (及搜索路径) 中找不到 #include 文件: {include_name}")