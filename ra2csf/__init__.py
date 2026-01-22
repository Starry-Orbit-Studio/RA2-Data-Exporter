# ra2csf/__init__.py
"""
ra2csf - 一个专为《红色警戒2》CSF 格式设计的，健壮且灵活的 Python 解析库。

该库能够解析 CSF V3.0 文件格式，自动处理头部信息、标签结构、
(W)RTS 字符串块以及 0xFF 异或解密，并以 Pythonic 的方式提供数据。

使用示例:
    from ra2csf import CSF

    # 从单个文件加载
    csf = CSF.from_file("ra2md.csf")
    
    # 从目录加载所有 .csf 文件，合并内容
    csf_all = CSF.from_directory("game/lang/chs")

    # 像字典一样访问标签
    if 'Name:GHOST' in csf_all:
        label = csf_all['Name:GHOST']
        print(f"标签值: {label.value}") # label.value 是解码后的字符串
        print(f"也可以直接打印: {label}")
"""
import collections.abc
import io
from dataclasses import dataclass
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
    代表一个或多个解析后的 CSF 文件集合，行为类似一个只读字典。
    它的键是标签名 (str)，值是 Label 对象。
    """

    def __init__(self, labels: Optional[Dict[str, Label]] = None):
        self._labels: Dict[str, Label] = labels if labels is not None else {}

    def __getitem__(self, key: str) -> Label:
        return self._labels[key]

    def __iter__(self):
        return iter(self._labels)

    def __len__(self) -> int:
        return len(self._labels)

    def __repr__(self) -> str:
        return f"<CSF collection with {len(self)} labels>"

    @classmethod
    def from_file(cls, path: Union[str, Path]) -> "CSF":
        """
        【工厂方法】从单个 .csf 文件加载并解析。
        """
        try:
            with open(path, "rb") as f:
                byte_data = f.read()
            return cls.from_bytes(byte_data)
        except FileNotFoundError:
            raise FileNotFoundError(f"CSF 文件未找到: {path}")
        except Exception as e:
            raise IOError(f"读取或解析 CSF 文件 '{path}' 时出错: {e}")

    @classmethod
    def from_directory(cls, dir_path: Union[str, Path], recursive: bool = False) -> "CSF":
        """
        【工厂方法】从指定目录加载所有 .csf 文件并合并它们。
        后加载的文件中的同名标签会覆盖先加载的。
        """
        path = Path(dir_path)
        if not path.is_dir():
            raise NotADirectoryError(f"提供的路径不是一个目录: {path}")

        all_labels: Dict[str, Label] = {}
        
        pattern = "**/*.csf" if recursive else "*.csf"
        csf_files = sorted(list(path.glob(pattern))) # 排序以保证加载顺序稳定
        
        if not csf_files:
            print(f"警告: 在目录 '{path}' 中未找到任何 .csf 文件。")

        for file in csf_files:
            try:
                csf_instance = cls.from_file(file)
                all_labels.update(csf_instance._labels) # 合并，同名则覆盖
            except Exception as e:
                print(f"警告: 解析文件 '{file}' 失败，已跳过。错误: {e}")

        return cls(all_labels)

    @classmethod
    def from_bytes(cls, data: bytes) -> "CSF":
        """
        【工厂方法】从字节数据加载并解析。
        """
        labels = cls._parse(data)
        return cls(labels)

    @staticmethod
    def _parse(data: bytes) -> Dict[str, Label]:
        """
        核心解析逻辑，负责解析 CSF 文件的二进制结构。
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
                name_for_error = name if 'name' in locals() and i == _ else 'Unknown'
                print(f"警告: 解析标签 '{name_for_error}' (索引 {i}) 时失败: {e}。")
                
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