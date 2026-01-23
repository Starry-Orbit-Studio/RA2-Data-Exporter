# wikiextractor.py
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

# 假设 ra2ini 库位于项目的根目录
PROJECT_ROOT = Path(__file__).parent
sys.path.insert(0, str(PROJECT_ROOT))
from ra2csf import CSF
from ra2ini import INI, IncludePolicy, Section, Value, LoadConfig


class WikiExtractor:
    """
    根据YAML配置文件，从RA2 INI文件中提取、处理并结构化数据为JSON。
    """
    def __init__(self, config_path: str):
        print("1. 正在加载配置文件...")
        self.config = self._load_yaml(config_path)

        self.mappings = self._load_optional_yaml(
            self.config.get("global", {}).get("mappings_file")
        )
        self.filters = self._load_optional_yaml(
            self.config.get("global", {}).get("filters_file")
        )

        print("2. 正在使用 'ra2ini' 库解析所有INI文件...")
        self.inis: INI = self._load_ini_data()

        print("3. 正在使用 'ra2csf' 库解析所有CSF文件...")
        self.csf_data: CSF = self._load_csf_data()

        self.json_output: Dict[str, Any] = {}
        print("初始化完成。")

    def _load_yaml(self, path: str) -> Dict[str, Any]:
        """安全地加载一个YAML文件。"""
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return yaml.safe_load(f)
        except FileNotFoundError:
            raise FileNotFoundError(f"错误: 配置文件 '{path}' 未找到。")
        except Exception as e:
            raise IOError(f"错误: 解析YAML文件 '{path}' 失败: {e}")

    def _load_optional_yaml(self, path: Optional[str]) -> Dict[str, Any]:
        """加载一个可选的YAML文件，如果文件不存在则返回空字典。"""
        if not path:
            return {}
        try:
            return self._load_yaml(path)
        except FileNotFoundError:
            print(f"  - 提示: 可选配置文件 '{path}' 未找到，将跳过。")
            return {}

    def _load_ini_data(self) -> INI:
        """使用ra2ini库加载主INI文件及其所有#include。"""
        global_config = self.config.get("global", {})
        ini_root = Path(global_config.get("ini_root", "."))
        ini_map = global_config.get("inis", {})

        if not ini_map:
            raise ValueError("错误: 配置文件中必须指定 'global.inis'。")

        loaded_inis = {}
        load_config = LoadConfig(policy=IncludePolicy.RELATIVE, search_paths=[ini_root])

        for nickname, filename in ini_map.items():
            path = ini_root / filename
            print(f"  - 正在加载 {nickname}: {path}")
            loaded_inis[nickname] = INI.from_file(path, config=load_config)
        
        return loaded_inis

    def _load_csf_data(self) -> CSF:
        """根据配置加载单个或目录中的所有 CSF 文件。"""
        global_config = self.config.get("global", {})
        ini_root = Path(global_config.get("ini_root", "."))
        csf_path_str = global_config.get("csf_path")

        if not csf_path_str:
            print("  - 提示: 配置文件中未指定 'global.csf_path'，将跳过CSF加载。")
            return CSF() # 返回一个空的 CSF 对象

        csf_path = ini_root / csf_path_str
        if not csf_path.exists():
            print(f"  - 警告: CSF路径 '{csf_path}' 不存在，将跳过。")
            return CSF()

        if csf_path.is_dir():
            print(f"  - 从目录 '{csf_path}' 加载所有 .csf 文件...")
            return CSF.from_directory(csf_path)
        elif csf_path.is_file():
            print(f"  - 从单个文件 '{csf_path}' 加载...")
            return CSF.from_file(csf_path)
        else:
            print(f"  - 警告: CSF路径 '{csf_path}' 既不是文件也不是目录。")
            return CSF()

    def extract(self) -> None:
        """执行主提取循环，处理所有定义的目标。"""
        print("\n4. 开始处理提取目标...")
        for target_config in self.config.get("targets", []):
            self._process_target(target_config)

        self._write_json()
        print("\n提取完成！")

    def _process_target(self, target_config: Dict[str, Any]) -> None:
        """处理单个目标，例如 'Infantry'。"""
        target_name = target_config["name"]
        print(f"\n--- 正在处理目标: {target_name} ---")

        self.json_output[target_name] = {}
        section_ids = self._get_section_ids_for_target(target_config)

        start_ini_key = target_config.get("from_sections", {}).get("in_ini", "rules")
        start_ini = self.inis.get(start_ini_key)
        print(f"  - 找到 {len(section_ids)} 个待处理的节。")
        for section_id in section_ids:
            if section_id in start_ini:
                section_data = self._extract_fields(
                    start_ini[section_id],
                    target_config["fields"],
                    start_ini_key
                )
                self.json_output[target_name][section_id] = section_data
            else:
                print(f"  - 警告: 在INI数据中找不到节 '[{section_id}]'，已跳过。")

    def _get_section_ids_for_target(self, target_config: Dict[str, Any]) -> List[str]:
        """根据配置（注册表、过滤器）获取要处理的节ID列表。"""
        from_config = target_config.get("from_sections", {})
        registry_name = from_config.get("registry")
        ini_key = from_config.get("in_ini", "rules")
        target_ini = self.inis.get(ini_key)

        if not target_ini or registry_name not in target_ini:
            print(f"  - 警告: 找不到注册表节 '[{registry_name}]' (在 INI: {ini_key} 中)。")
            return []

        # 从注册表获取所有ID
        all_ids = {val.data for val in target_ini[registry_name].registration_list}

        # 应用过滤器
        filter_key = from_config.get("filter_key")
        if filter_key and filter_key in self.filters:
            filter_cfg = self.filters[filter_key]
            whitelist = set(filter_cfg.get("whitelist", []))
            blacklist = set(filter_cfg.get("blacklist", []))
            if whitelist:
                all_ids = all_ids.intersection(whitelist)
            if blacklist:
                all_ids = all_ids.difference(blacklist)

        return sorted(list(all_ids))

    def _extract_fields(self, section: Section, fields_config: Dict[str, Any], current_ini_key: str) -> Dict[str, Any]:
        """
        从单个Section中根据配置递归提取所有字段。
        这是整个提取器的核心。
        """
        result: Dict[str, Any] = {}
        for field_name, field_config in fields_config.items():
            field_type = field_config.get("type", "string")

            if field_type == "relation":
                # 将当前的 INI 标识符传下去，方便后续查找
                result[field_name] = self._handle_relation(section, field_config, current_ini_key)
            else:
                keys_to_try = field_config.get("keys", [])
                if "key" in field_config:
                    keys_to_try = [field_config["key"]]
                
                raw_value = None
                for k in keys_to_try:
                    if k == "$ID": # 特殊占位符：使用节的名字本身
                        raw_value = section.name
                        break
                    if k in section:
                        raw_value = section[k].data
                        break
                
                if raw_value is not None:
                    result[field_name] = self._transform_value(
                        raw_value, field_type, field_config.get("map_name")
                    )
        return result

    def _handle_relation(self, section: Section, rel_config: Dict[str, Any], current_ini_key: str) -> Any:
        """处理关系追溯，包括单关系和多关系列表。"""
        is_multiple = rel_config.get("multiple", False)
        follow_config = rel_config.get("follow")
        # 决定去哪个 INI 找，如果不写，默认保持在当前的 INI
        target_ini_key = rel_config.get("in_ini", current_ini_key)
        target_ini = self.inis.get(target_ini_key)

        if not follow_config or not target_ini:
            return None

        def get_target_section_id(config: Dict[str, Any]) -> List[str]:
            """从当前节中获取目标节的 ID。"""
            # 支持回退查找目标 ID
            keys = config.get("lookup_keys", [])
            if "key" in config:
                keys = [config["key"]]
            
            for k in keys:
                if k == "$ID": return [section.name]
                if k in section: return [section[k].data]
            return []

        # 获取需要跳转的目标 ID 列表
        if is_multiple:
            ids = []
            for k in rel_config.get("keys", []):
                if k in section: ids.append(section[k].data)
        else:
            ids = get_target_section_id(rel_config)

        # 执行跳转解析
        results = []
        for rid in ids:
            if rid in target_ini:
                # 递归调用 _extract_fields，注意更新当前的 INI key
                data = self._extract_fields(target_ini[rid], follow_config["fields"], target_ini_key)
                if data: results.append(data)
        
        return results if is_multiple else (results[0] if results else None)

    def _transform_value(self, value: str, transform_type: str, map_name: Optional[str] = None) -> Any:
        """根据类型对原始字符串值进行转换。"""
        try:
            if transform_type == "csf":
                if self.csf_data and value in self.csf_data:
                    return self.csf_data[value].value
                return value
            if transform_type == "integer":
                return int(value)
            if transform_type == "float":
                return float(value)
            if transform_type == "boolean":
                return value.lower() in ['yes', 'true', '1']
            if transform_type == "string_array":
                return [item.strip() for item in value.split(',')]
            if transform_type == "float_array":
                return [float(item.strip()) for item in value.split(',')]
            if transform_type == "map" and map_name:
                return self.mappings.get(map_name, {}).get(value, value) # 如果找不到映射，返回原值
            return value # 默认为 string
        except (ValueError, TypeError):
            # 转换失败时，返回原始字符串以保证鲁棒性
            return value

    def _write_json(self) -> None:
        """将提取结果写入JSON文件。"""
        output_path_str = self.config.get("global", {}).get("output_json_path")
        if not output_path_str:
            print("警告: 未在配置中指定 'global.output_json_path'，不写入文件。")
            return

        output_path = Path(output_path_str)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        
        try:
            with open(output_path, 'w', encoding='utf-8') as f:
                json.dump(self.json_output, f, ensure_ascii=False, indent=2)
            print(f"成功将数据写入到: {output_path}")
        except Exception as e:
            print(f"错误: 写入JSON文件 '{output_path}' 失败: {e}")


if __name__ == "__main__":
    # 使用方法：在命令行中运行 python wikiextractor.py
    # 确保 config.yaml, mappings.yaml, filters.yaml 文件在同一目录下
    try:
        extractor = WikiExtractor("config.yaml")
        extractor.extract()
    except Exception as e:
        print(f"\n程序发生致命错误: {e}")
        sys.exit(1)