# ra2csf/__init__.py
"""
ra2csf - 一个专为《红色警戒2》设计的，健壮且灵活的 Python 解析库，
现已同时支持二进制 CSF 格式与文本 LLF 格式。

该库能够解析 CSF V3.0 文件格式，自动处理头部信息、标签结构、
(W)RTS 字符串块以及 0xFF 异或解密。同时，它也能解析 LLF 格式的
文本文件，支持多行、注释和折叠块语法。所有数据源最终都以
统一、Pythonic 的方式提供。

使用示例:
    from ra2csf import CSF

    # 从 CSF 文件加载
    csf_bin = CSF.from_file("ra2md.csf")

    # 从 LLF 文件加载
    csf_text = CSF.from_file("stringtable01.llf")

    # 从目录加载所有 .csf 和 .llf 文件，合并内容
    csf_all = CSF.from_directory("game/lang/chs")

    # 像字典一样访问标签
    if 'Name:GHOST' in csf_all:
        label = csf_all['Name:GHOST']
        print(f"标签值: {label.value}") # label.value 是解码后的字符串
        print(f"也可以直接打印: {label}")
"""
import collections.abc
import io
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Dict, List, Optional, Union

# 定义模块的公共 API
__all__ = ["CSF", "Label"]


@dataclass(frozen=True)
class Label:
    """
    代表一个 CSF 标签及其值和元数据。这是一个不可变的数据类。
    """
    name: str  # 标签名，例如 "Name:GHOST"
    value: str  # 解码后的字符串值
    extra_value: Optional[str] = None  # (可选) RTS 块中的额外字符串值

    def __str__(self) -> str:
        """返回值的字符串表示形式，方便直接使用。"""
        return self.value

    def __repr__(self) -> str:
        """提供一个清晰的调试表示形式，截断过长的值。"""
        display_value = self.value.replace('\n', '\\n')
        if len(display_value) > 40:
            display_value = display_value[:37] + '...'
        return f"Label(name='{self.name}', value='{display_value}')"


class CSF(collections.abc.Mapping):
    """
    代表一个或多个解析后的 CSF/LLF 文件集合，行为类似一个只读字典。
    它的键是标签名 (str)，值是 Label 对象。
    """

    _PLACEHOLDER_RE = re.compile(r"<&\s*([^>]+?)\s*>")

    def __init__(self, labels: Optional[Dict[str, Label]] = None):
        self._labels: Dict[str, Label] = labels if labels is not None else {}
        # 创建一个从 小写键 -> 原始大小写键 的映射，用于快速、不区分大小写的查找
        self._key_map: Dict[str, str] = {k.lower(): k for k in self._labels}
        # 在初始化结束时，解析所有值中的占位符
        if self._labels:
            self._resolve_all_placeholders()

    def __getitem__(self, key: str) -> Label:
        try:
            # 1. 将查询的 key 转为小写
            lower_key = key.lower()
            # 2. 从映射中找到原始大小写的 key
            original_key = self._key_map[lower_key]
            # 3. 使用原始 key 从主字典中返回值
            return self._labels[original_key]
        except KeyError:
            # 抛出标准的 KeyError，并显示用户最初请求的 key
            raise KeyError(f"'{key}' not found in CSF collection.")

    def __contains__(self, key: object) -> bool:
        """
        实现不区分大小写的 'in' 操作符检查。
        """
        if not isinstance(key, str):
            return False
        return key.lower() in self._key_map

    def __iter__(self):
        return iter(self._labels)

    def __len__(self) -> int:
        return len(self._labels)

    def __repr__(self) -> str:
        return f"<CSF collection with {len(self)} labels>"

    def _resolve_all_placeholders(self):
        """
        遍历所有标签，解析并替换形如 <&OtherLabel> 的占位符。
        这个过程是递归的，并能处理循环引用和不存在的键。
        """
        resolved_cache: Dict[str, str] = {}

        def _resolve_value(label_name: str, resolution_path: set) -> str:
            """
            递归解析单个标签的值，使用缓存和循环检测。
            """
            try:
                # 利用 __getitem__ 实现不区分大小写的查找
                label_obj = self[label_name]
                canonical_name = label_obj.name
            except KeyError:
                # 如果占位符引用的键不存在，此异常将被捕获并处理
                raise

            # 1. 检查缓存
            if canonical_name in resolved_cache:
                return resolved_cache[canonical_name]

            # 2. 检查循环引用
            if canonical_name in resolution_path:
                path_str = " -> ".join(list(resolution_path) + [canonical_name])
                print(f"警告: 检测到循环引用，解析中断: {path_str}")
                return label_obj.value  # 返回原始值以中断循环

            resolution_path.add(canonical_name)

            # 3. 定义替换函数并执行替换
            def replacer(match):
                placeholder_key = match.group(1).strip()
                try:
                    # 递归解析占位符
                    return _resolve_value(placeholder_key, resolution_path)
                except KeyError:
                    print(f"警告: 在解析 '{canonical_name}' 时，找不到占位符引用的标签: '{placeholder_key}'")
                    return match.group(0)  # 返回原始占位符

            resolved_value = self._PLACEHOLDER_RE.sub(replacer, label_obj.value)

            # 4. 清理路径并缓存结果
            resolution_path.remove(canonical_name)
            resolved_cache[canonical_name] = resolved_value
            return resolved_value

        # 创建一组带有解析后值的新 Label 对象
        updated_labels: Dict[str, Label] = {}
        for name, current_label in self._labels.items():
            try:
                resolved_string = _resolve_value(name, set())
                # 使用 dataclasses.replace 创建一个新的、不可变的 Label 实例
                updated_labels[name] = replace(current_label, value=resolved_string)
            except Exception as e:
                print(f"错误: 解析标签 '{name}' 的占位符时发生意外错误: {e}")
                updated_labels[name] = current_label # 保留原始标签

        # 原子性地更新内部标签字典
        self._labels = updated_labels

    @classmethod
    def from_file(cls, path: Union[str, Path]) -> "CSF":
        """
        【工厂方法】从单个 .csf 或 .llf 文件加载并解析。
        该方法会根据文件扩展名自动选择合适的解析器。
        """
        filepath = Path(path)
        try:
            if filepath.suffix.lower() == '.llf':
                with open(filepath, "r", encoding="utf-8") as f:
                    text_data = f.read()
                return cls.from_llf_string(text_data)
            elif filepath.suffix.lower() == '.csf':
                 with open(filepath, "rb") as f:
                    byte_data = f.read()
                 return cls.from_bytes(byte_data)
            else:
                raise ValueError(f"不支持的文件类型: '{filepath.suffix}'. 只支持 .csf 和 .llf 文件。")

        except FileNotFoundError:
            raise FileNotFoundError(f"文件未找到: {filepath}")
        except Exception as e:
            raise IOError(f"读取或解析文件 '{filepath}' 时出错: {e}")

    @classmethod
    def from_directory(cls, dir_path: Union[str, Path], recursive: bool = False) -> "CSF":
        """
        【工厂方法】从指定目录加载所有 .csf 和 .llf 文件并合并它们。
        文件会按名称排序加载，后加载的文件中的同名标签会覆盖先加载的。
        """
        path = Path(dir_path)
        if not path.is_dir():
            raise NotADirectoryError(f"提供的路径不是一个目录: {path}")

        all_labels: Dict[str, Label] = {}

        pattern = "**/*" if recursive else "*"
        name_pattern = re.compile(r"ra2md|stringtable\d{2}", re.IGNORECASE)
        # 筛选出支持的文件类型并排序
        supported_files = sorted([
            p for p in path.glob(pattern)
            if p.is_file()
            and p.suffix.lower() in ('.csf', '.llf')
            and name_pattern.fullmatch(p.stem)
        ])

        if not supported_files:
            print(f"警告: 在目录 '{path}' 中未找到任何 .csf 或 .llf 文件。")

        for file in supported_files:
            try:
                # from_file 会自动处理文件类型
                csf_instance = cls.from_file(file)
                all_labels.update(csf_instance._labels) # 合并，同名则覆盖
            except Exception as e:
                print(f"警告: 解析文件 '{file}' 失败，已跳过。错误: {e}")

        return cls(all_labels)

    @classmethod
    def from_bytes(cls, data: bytes) -> "CSF":
        """
        【工厂方法】从字节数据加载并解析 CSF 格式。
        """
        labels = cls._parse_csf(data)
        return cls(labels)

    @classmethod
    def from_llf_string(cls, text_data: str) -> "CSF":
        """
        【工厂方法】从字符串加载并解析 LLF 格式。
        """
        labels = cls._parse_llf(text_data)
        return cls(labels)

    @staticmethod
    def _parse_llf(text_data: str) -> Dict[str, Label]:
        """
        核心 LLF 解析逻辑，负责解析类 YAML 的文本格式。
        此实现旨在模拟 C++ 版本的行为。
        """
        values: Dict[str, str] = {}
        last_key: Optional[str] = None
        is_folded_pending: bool = False  # 对应 C++ 中的 forgetLine 状态

        for line in text_data.splitlines():
            # 1. 处理行内注释
            stripped_line = line.split(' #', 1)[0]

            # 2. 跳过空行或全行注释
            if not stripped_line.strip() or stripped_line.lstrip().startswith('#'):
                continue

            # 3. 处理多行文本（延续行）
            if stripped_line.startswith("  "):
                if not last_key:
                    # 孤立的缩进行，跳过
                    continue

                content = stripped_line[2:]

                if is_folded_pending:
                    # 这是折叠块 (>-) 后的第一行内容，直接拼接
                    values[last_key] += content
                    is_folded_pending = False
                else:
                    # 普通的多行文本，前加换行符
                    values[last_key] += '\n' + content

            # 4. 处理新的键值对
            else:
                try:
                    key_part, value_part = stripped_line.split(": ", 1)
                    key = key_part.strip()
                    last_key = key

                    if value_part.strip() == ">-":
                        # 标记为折叠块模式，等待下一行内容
                        values[key] = ""
                        is_folded_pending = True
                    else:
                        # 普通的单行键值对
                        values[key] = value_part
                        is_folded_pending = False
                except ValueError:
                    # 行中不含 ": "，不是合法的键值对，跳过
                    last_key = None
                    continue

        # 将解析出的字符串字典转换为 Label 对象字典
        return {name: Label(name=name, value=val) for name, val in values.items()}

    @staticmethod
    def _parse_csf(data: bytes) -> Dict[str, Label]:
        """
        核心 CSF 解析逻辑，负责解析 CSF 文件的二进制结构。
        (原 _parse 方法重命名)
        """
        if len(data) < 24 or data[:4] != b' FSC':
            raise ValueError("文件格式无效或文件过小：不是有效的 CSF 文件。")

        # --- 1. 读取头部信息 ---
        # CSF 版本 (通常是 3)
        csf_version = int.from_bytes(data[4:8], 'little')
        if csf_version != 3:
            print(f"警告: CSF 文件版本为 {csf_version}，此解析器为 V3 设计，可能存在兼容性问题。")

        num_labels = int.from_bytes(data[8:12], 'little')

        # --- 2. 标签块的起始偏移量 ---
        current_offset = 24

        parsed_labels: Dict[str, Label] = {}

        for i in range(num_labels):
            # 检查剩余数据是否足够读取 LBL 头部
            if current_offset + 12 > len(data):
                print(f"警告: 文件数据在预期标签块之前已耗尽 (标签 {i+1}/{num_labels})，解析终止。")
                break

            # 验证 ' LBL' 标记
            if data[current_offset : current_offset + 4] != b' LBL':
                raise ValueError(f"在偏移量 {current_offset} 处未找到预期的 ' LBL' 标记。文件可能已损坏。")

            name = f"UnknownLabel_{i}" # 预设名称以防解析失败
            try:
                ptr = current_offset

                # --- 解析 LBL 头部 ---
                num_pairs = int.from_bytes(data[ptr + 4 : ptr + 8], 'little')
                name_len = int.from_bytes(data[ptr + 8 : ptr + 12], 'little')

                ptr += 12 # 移动指针到标签名处
                name = data[ptr : ptr + name_len].decode('ascii')
                ptr += name_len

                # --- 解析字符串对 ---
                # 虽然游戏只用第一个，但为了完整性我们解析所有
                value = ""
                extra_value = None

                for j in range(num_pairs):
                    tag = data[ptr : ptr + 4]
                    ptr += 4

                    if tag == b' RTS': # 只有 Value
                        value_len = int.from_bytes(data[ptr : ptr + 4], 'little')
                        ptr += 4
                        encrypted_value = data[ptr : ptr + value_len * 2]
                        ptr += value_len * 2

                        # 只保存第一个字符串对的值，符合游戏行为
                        if j == 0:
                            value = bytes(b ^ 0xFF for b in encrypted_value).decode('utf-16-le')

                    elif tag == b'WRTS': # Value 和 ExtraValue
                        # 解析 Value
                        value_len = int.from_bytes(data[ptr : ptr + 4], 'little')
                        ptr += 4
                        encrypted_value = data[ptr : ptr + value_len * 2]
                        ptr += value_len * 2

                        if j == 0:
                            value = bytes(b ^ 0xFF for b in encrypted_value).decode('utf-16-le')

                        # 解析 ExtraValue
                        extra_value_len = int.from_bytes(data[ptr : ptr + 4], 'little')
                        ptr += 4

                        # ExtraValue 是 ASCII
                        if j == 0:
                            extra_value = data[ptr : ptr + extra_value_len].decode('ascii')
                        ptr += extra_value_len
                    else:
                        raise ValueError(f"在标签 '{name}' 的第 {j+1} 个字符串对处发现未知标记 {tag!r}。")

                # 将解析结果存入字典，后出现的同名标签会覆盖前面的，符合游戏行为
                parsed_labels[name] = Label(name=name, value=value, extra_value=extra_value)

                # 更新主偏移量到下一个 LBL 块的起始位置
                current_offset = ptr

            except (IndexError, UnicodeDecodeError, ValueError) as e:
                # 如果某个块确实无法解析，打印详细错误并尝试恢复
                print(f"警告: 解析标签 '{name}' (索引 {i}) 时失败: {e}。")

                # 恢复机制：尝试在当前位置后查找下一个 LBL
                next_lbl_pos = data.find(b' LBL', current_offset + 4)
                if next_lbl_pos == -1:
                    print("警告: 无法找到更多 LBL 块，解析终止。")
                    break
                current_offset = next_lbl_pos
                continue

        if len(parsed_labels) != num_labels:
            print(f"警告: 文件头声明有 {num_labels} 个标签，但最终解析出 {len(parsed_labels)} 个。文件可能不完整或已损坏。")

        return parsed_labels