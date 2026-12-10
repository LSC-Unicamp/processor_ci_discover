"""
Chisel/SpinalHDL/Scala Manager Module

This module provides utilities for handling Chisel and SpinalHDL projects:
- Finding and parsing Scala files
- Extracting Module/Component definitions (class X extends Module/Component)
- Building dependency graphs from Module instantiations
- Identifying top-level modules
- Generating or modifying main App files
- Managing build.sbt configuration
- Running SBT to emit Verilog

Supported HDLs:
- Chisel 3.x (class X extends Module)
- SpinalHDL (class X extends Component)

Main functions:
- find_scala_files: Locates all Scala files in a directory
- extract_chisel_modules: Extracts Chisel Module and SpinalHDL Component definitions
- build_chisel_dependency_graph: Builds module instantiation graph
- find_top_module: Identifies the top-level module (not instantiated by others)
- generate_main_app: Creates or modifies main App to call top module
- configure_build_file: Ensures build file (build.sbt or build.sc) is properly configured
- emit_verilog: Runs SBT to generate Verilog output
"""

import os
import re
import glob
import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from processor_discover.sources.heuristics import (
    HDL_EXTRA_FUNCTIONAL_UNIT_TERMS,
    UTILITY_PATTERNS,
    ensure_mapping as _ensure_mapping,
    is_functional_unit_name,
    is_interface_module_name,
    is_micro_stage_name as _is_micro_stage_name,
    is_peripheral_like_name as _is_peripheral_like_name,
    reachable_size as _reachable_size,
)
from processor_discover.generation.preparation_isolation import source_owned_noop_home


def _is_functional_unit_name(name: str) -> bool:
    return is_functional_unit_name(name, extra_terms=HDL_EXTRA_FUNCTIONAL_UNIT_TERMS)


def _is_interface_module_name(name: str) -> bool:
    return is_interface_module_name(name, suffixes=("if",))


def find_scala_files(directory: str) -> List[str]:
    """Find all Scala files in the given directory.

    Args:
        directory (str): Root directory to search

    Returns:
        List[str]: List of absolute paths to Scala files
    """
    scala_files = []

    # Common directories to exclude (test directories, build artifacts, etc.)
    exclude_dirs = ["target", "project/target", "test", "tests", ".git"]

    for scala_file in glob.glob(f"{directory}/**/*.scala", recursive=True):
        # Skip files in excluded directories
        relative_path = os.path.relpath(scala_file, directory)
        if any(excl in relative_path for excl in exclude_dirs):
            continue

        # Skip broken symlinks
        if os.path.islink(scala_file) and not os.path.exists(scala_file):
            continue

        scala_files.append(os.path.abspath(scala_file))

    return scala_files


def extract_chisel_modules(scala_files: List[str]) -> List[Tuple[str, str]]:
    """Extract Chisel/SpinalHDL Module/Component definitions from Scala files.

    Looks for patterns like:
    Chisel:
    - class X extends Module
    - class X extends RawModule
    - class X extends LazyModule (Rocket Chip diplomacy)
    - class X(params) extends Module
    - object X extends Module

    SpinalHDL:
    - class X extends Component
    - class X(params) extends Component
    - object X extends Component

    Args:
        scala_files (List[str]): List of Scala file paths

    Returns:
        List[Tuple[str, str]]: List of (module_name, file_path) tuples
    """
    modules = []

    # Pattern to match Chisel module definitions and SpinalHDL Component definitions
    # Matches: class/object Name [generic params] [constructor params] extends Module/RawModule/LazyModule/Component
    module_pattern = re.compile(
        r"^\s*(?:class|object)\s+(\w+)(?:\[.*?\])?\s*(?:\(.*?\))?\s*extends\s+(?:(?:Raw)?Module|LazyModule|Component)\b",
        re.MULTILINE,
    )

    # Also match classes that extend classes ending with "Base", "Core", "Module", "Tile" (likely module bases)
    # This catches cases like: class XSCore extends XSCoreBase
    base_class_pattern = re.compile(
        r"^\s*(?:class|object)\s+(\w+)(?:\[.*?\])?\s*(?:\(.*?\))?\s*extends\s+(\w+(?:Base|Core|Module|Tile|Top|Subsystem))\b",
        re.MULTILINE,
    )

    for file_path in scala_files:
        try:
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()

            # Remove block comments /* ... */
            content = re.sub(r"/\*.*?\*/", "", content, flags=re.DOTALL)
            # Remove line comments // ...
            content = re.sub(r"//.*?$", "", content, flags=re.MULTILINE)

            # Find all module definitions (direct Module/LazyModule extensions)
            matches = module_pattern.findall(content)
            for module_name in matches:
                modules.append((module_name, file_path))

            # Also find classes extending base classes (indirect module extensions)
            base_matches = base_class_pattern.findall(content)
            for module_name, base_class in base_matches:
                # Only add if not already found (avoid duplicates)
                if not any(m[0] == module_name and m[1] == file_path for m in modules):
                    modules.append((module_name, file_path))

        except Exception as e:
            print(f"[WARNING] Error parsing {file_path}: {e}")
            continue

    return modules


def find_module_instantiations(file_path: str) -> Set[str]:
    """Find all Module instantiations in a Scala file.

    Looks for patterns like:
    - Module(new X)
    - Module(new X())
    - Module(new X(params))

    Args:
        file_path (str): Path to Scala file

    Returns:
        Set[str]: Set of instantiated module names
    """
    instantiations = set()

    # Pattern to match Module instantiations
    instantiation_pattern = re.compile(r"Module\s*\(\s*new\s+(\w+)(?:\(|[\s)])")

    try:
        with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()

        # Remove comments
        content = re.sub(r"/\*.*?\*/", "", content, flags=re.DOTALL)
        content = re.sub(r"//.*?$", "", content, flags=re.MULTILINE)

        # Find all instantiations
        matches = instantiation_pattern.findall(content)
        instantiations.update(matches)

    except Exception as e:
        print(f"[WARNING] Error analyzing {file_path}: {e}")

    return instantiations


def build_chisel_dependency_graph(
    modules: List[Tuple[str, str]],
) -> Tuple[Dict[str, List[str]], Dict[str, List[str]]]:
    """Build dependency graph for Chisel modules.

    Args:
        modules (List[Tuple[str, str]]): List of (module_name, file_path) tuples

    Returns:
        Tuple[Dict, Dict]: (module_graph, module_graph_inverse)
            - module_graph: module_name -> list of instantiated modules
            - module_graph_inverse: module_name -> list of modules that instantiate it
    """
    module_graph = {}  # module -> list of modules it instantiates
    module_graph_inverse = {}  # module -> list of modules that instantiate it

    # Build module name to file mapping
    module_to_file = {}
    for module_name, file_path in modules:
        module_to_file[module_name] = file_path

    # Initialize graphs
    for module_name in module_to_file.keys():
        module_graph[module_name] = []
        module_graph_inverse[module_name] = []

    # Build dependency relationships
    for module_name, file_path in modules:
        instantiated_modules = find_module_instantiations(file_path)

        for inst_module in instantiated_modules:
            if inst_module in module_to_file:
                # module_name instantiates inst_module
                module_graph[module_name].append(inst_module)
                module_graph_inverse[inst_module].append(module_name)

    return module_graph, module_graph_inverse


def find_top_module(
    module_graph: Dict[str, List[str]],
    module_graph_inverse: Dict[str, List[str]],
    modules: List[Tuple[str, str]],
    repo_name: str = None,
) -> Optional[str]:
    """Identify the top-level module using sophisticated scoring algorithm from config_generator.

    Uses the same comprehensive heuristics as the main Verilog/SystemVerilog ranking:
    - Repository name matching (highest priority)
    - Architectural indicators (CPU, core, processor)
    - Structural analysis (parent/child relationships)
    - Negative indicators (peripherals, test benches, utilities)

    Args:
        module_graph (Dict): module -> list of instantiated modules
        module_graph_inverse (Dict): module -> list of modules that instantiate it
        modules (List[Tuple[str, str]]): List of (module_name, file_path) tuples
        repo_name (str): Repository name for heuristic matching

    Returns:
        Optional[str]: Name of the top module, or None if not found
    """
    if not module_graph:
        print("[WARNING] Empty module graph")
        return None

    # Find zero-parent modules (top-level candidates)
    zero_parent_modules = [
        module
        for module in module_graph.keys()
        if not module_graph_inverse.get(module, [])
    ]

    # Find low-parent modules (1-2 instantiations - potential cores)
    low_parent_modules = [
        module
        for module in module_graph.keys()
        if len(module_graph_inverse.get(module, [])) in [1, 2]
    ]

    # Core/CPU modules with few parents
    core_cpu_modules = []
    for module in module_graph.keys():
        name_lower = module.lower()
        num_parents = len(module_graph_inverse.get(module, []))
        if num_parents <= 3 and any(
            pat in name_lower for pat in ["core", "cpu", "processor", "riscv"]
        ):
            if not any(
                bad in name_lower
                for bad in ["test", "tb", "bench", "periph", "uart", "spi", "gpio"]
            ):
                core_cpu_modules.append(module)

    # Repository name matches
    repo_name_matches = []
    if repo_name:
        repo_lower = repo_name.lower().replace("-", "").replace("_", "")
        for module in module_graph.keys():
            name_lower = module.lower().replace("_", "")
            if repo_lower in name_lower or name_lower in repo_lower:
                repo_name_matches.append(module)

    # Combine candidates
    candidates = list(
        set(
            zero_parent_modules
            + low_parent_modules
            + core_cpu_modules
            + repo_name_matches
        )
    )

    if not candidates:
        candidates = list(module_graph.keys())

    if not candidates:
        print("[WARNING] No valid candidates found")
        return None

    repo_lower = (repo_name or "").lower()
    scored = []

    # Normalize repo name
    repo_normalized = repo_lower.replace("-", "").replace("_", "")

    for c in candidates:
        reach = _reachable_size(
            module_graph, c
        )  # How many modules does this instantiate
        score = reach * 10  # Base score from connectivity
        name_lower = c.lower()
        name_normalized = name_lower.replace("_", "")

        # REPOSITORY NAME MATCHING (Highest Priority)
        if repo_normalized and len(repo_normalized) > 2 and c in module_graph:
            if repo_normalized == name_normalized:
                score += 50000
            elif repo_normalized in name_normalized:
                score += 40000
            elif name_normalized in repo_normalized:
                score += 35000
            else:
                # Initialism matching
                repo_words = repo_lower.replace("_", "-").split("-")
                if len(repo_words) >= 2:
                    initialism = "".join(word[0] for word in repo_words if word)
                    if name_lower.startswith(initialism + "_"):
                        if any(
                            x in name_lower
                            for x in [
                                "core",
                                "processor",
                                "cpu",
                                "unicore",
                                "multicore",
                            ]
                        ):
                            score += 45000

                # Fuzzy matching
                clean_repo = repo_lower
                clean_module = name_lower
                for pattern in ["_cpu", "_core", "cpu_", "core_", "_top", "top_"]:
                    clean_repo = clean_repo.replace(pattern, "")
                    clean_module = clean_module.replace(pattern, "")
                if clean_repo == clean_module and len(clean_repo) > 1:
                    score += 30000
                elif clean_repo in clean_module or clean_module in clean_repo:
                    score += 20000

        # SPECIAL CASE: "Top" module
        if name_lower == "top" and repo_lower:
            repo_name_exists = any(
                repo_lower == mod.lower() for mod in module_graph.keys()
            )
            if not repo_name_exists:
                score += 48000

        # ARCHITECTURAL INDICATORS
        if any(term in name_lower for term in ["cpu", "processor"]):
            score += 2000
        if "microcontroller" in name_lower:
            score += 3000

        # CPU TOP MODULE DETECTION
        cpu_top_patterns = [
            f"{repo_lower}_top",
            f"top_{repo_lower}",
            f"{repo_lower}_cpu",
            f"cpu_{repo_lower}",
            "cpu_top",
            "core_top",
            "processor_top",
            "riscv_top",
            "risc_top",
        ]
        if repo_lower:
            cpu_top_patterns.extend(
                [repo_lower, f"{repo_lower}_core", f"core_{repo_lower}"]
            )

        for pattern in cpu_top_patterns:
            if name_lower == pattern:
                if not any(
                    unit in name_lower
                    for unit in [
                        "fadd",
                        "fmul",
                        "fdiv",
                        "fsqrt",
                        "fpu",
                        "div",
                        "mul",
                        "alu",
                    ]
                ):
                    score += 45000
                    break

        # DIRECT CORE NAME PATTERNS
        if name_lower == "core":
            score += 40000

        if repo_lower and name_lower == repo_lower:
            score += 25000

        # XSCore, XXXCore pattern - very strong signal
        if name_lower.endswith("core") and len(name_lower) <= 10:
            # This is likely "{Project}Core" pattern like XSCore, RocketCore, etc.
            score += 60000

        # Specific CPU core boost
        if "core" in name_lower and repo_lower:
            if any(
                unit in name_lower
                for unit in [
                    "fadd",
                    "fmul",
                    "fdiv",
                    "fsqrt",
                    "fpu",
                    "div",
                    "mul",
                    "alu",
                    "mem",
                    "cache",
                    "bus",
                    "_ctrl",
                    "ctrl_",
                    "reg",
                    "decode",
                    "fetch",
                    "exec",
                    "forward",
                    "hazard",
                    "pred",
                    "shift",
                    "barrel",
                    "adder",
                    "mult",
                    "divider",
                    "encoder",
                    "decoder",
                ]
            ):
                if "microcontroller" not in name_lower:
                    score -= 15000
            elif "subsys" in name_lower or "subsystem" in name_lower:
                score -= 8000
            elif (
                name_lower == f"{repo_lower}_core" or name_lower == f"core_{repo_lower}"
            ):
                score += 25000
            elif name_lower.endswith("_core"):
                score += 20000
            elif repo_lower in name_lower and "core" in name_lower:
                score += 15000

        if "core" in name_lower:
            if any(
                unit in name_lower
                for unit in [
                    "fadd",
                    "fmul",
                    "fdiv",
                    "fsqrt",
                    "fpu",
                    "div",
                    "mul",
                    "alu",
                ]
            ):
                score -= 10000
            elif not ("microcontroller" in name_lower) and any(
                unit in name_lower
                for unit in [
                    "mem",
                    "cache",
                    "bus",
                    "_ctrl",
                    "ctrl_",
                    "reg",
                    "decode",
                    "fetch",
                    "exec",
                    "forward",
                    "hazard",
                    "pred",
                    "shift",
                    "barrel",
                    "adder",
                    "mult",
                    "divider",
                    "encoder",
                    "decoder",
                ]
            ):
                score -= 5000
            else:
                score += 1500

        if any(arch in name_lower for arch in ["riscv", "risc", "mips", "arm"]):
            score += 1000

        if name_lower.endswith("_top") or name_lower.startswith("top_"):
            score += 800

        # Penalize functional units
        if _is_functional_unit_name(name_lower):
            score -= 12000
        if _is_micro_stage_name(name_lower):
            score -= 40000
        if _is_interface_module_name(name_lower):
            score -= 12000

        # SOC penalty
        if "soc" in name_lower:
            score -= 5000

        # TileLink infrastructure penalty - these are bus/crossings, not cores
        if name_lower.startswith("tl") and any(
            pat in name_lower
            for pat in [
                "crossing",
                "async",
                "rational",
                "buffer",
                "width",
                "monitor",
                "fragmenter",
                "hint",
                "xbar",
                "arbiter",
            ]
        ):
            score -= 20000

        # Crypto/accelerator penalty - these are not CPU cores
        if any(
            pat in name_lower
            for pat in ["crypto", "aes", "sha", "rsa", "nist", "cipher"]
        ):
            score -= 25000

        # Crossing/bridge penalty - infrastructure modules
        if (
            any(pat in name_lower for pat in ["xing", "crossing", "mute", "rational"])
            and "core" not in name_lower
        ):
            score -= 20000

        # Source/sink node penalty - these are diplomacy infrastructure
        if any(
            pat in name_lower
            for pat in ["sourcenode", "sinknode", "tomodule", "tobundle"]
        ):
            score -= 25000

        # STRUCTURAL HEURISTICS
        num_children = len(module_graph.get(c, []))
        num_parents = len(module_graph_inverse.get(c, []))

        is_likely_core = (
            num_parents >= 1
            and num_parents <= 3
            and any(pattern in name_lower for pattern in ["core", "cpu", "processor"])
            and not any(
                bad in name_lower
                for bad in ["_top", "top_", "soc", "system", "wrapper"]
            )
        )

        if is_likely_core and num_children > 2:
            score += 25000
        elif num_children > 10 and num_parents == 0:
            score += 1000
        elif num_children > 5 and num_parents <= 1:
            score += 500
        elif num_children > 2:
            score += 200

        # NEGATIVE INDICATORS
        if any(
            pattern in name_lower
            for pattern in [
                "_tb",
                "tb_",
                "test",
                "bench",
                "compliance",
                "verify",
                "checker",
                "monitor",
                "fpv",
                "bind",
                "assert",
            ]
        ):
            score -= 10000

        peripheral_terms = [
            "uart",
            "spi",
            "i2c",
            "gpio",
            "timer",
            "dma",
            "plic",
            "clint",
            "baud",
            "fifo",
            "ram",
            "rom",
            "cache",
            "pwm",
            "aon",
            "hclk",
            "oitf",
            "wrapper",
            "regs",
        ]
        if any(term in name_lower for term in peripheral_terms):
            score -= 5000

        if _is_peripheral_like_name(name_lower):
            score -= 15000

        peripheral_prefixes = ["sirv_", "apb_", "axi_", "ahb_", "wb_", "avalon_"]
        if any(name_lower.startswith(prefix) for prefix in peripheral_prefixes):
            score -= 7000

        if any(pattern in name_lower for pattern in ["debug", "jtag", "bram"]):
            score -= 2000

        if any(name_lower.startswith(pat) for pat in UTILITY_PATTERNS):
            score -= 2000

        if reach < 2:
            score -= 1000

        if len(name_lower) > 25:
            score -= len(name_lower) * 5
        elif len(name_lower) < 6:
            score += 100

        scored.append((score, reach, c))

    # Sort by score (descending), then by reach, then by name
    scored.sort(reverse=True, key=lambda t: (t[0], t[1], t[2]))

    # Filter out micro-stage and interface modules
    ranked = [c for score, _, c in scored if score > -5000]
    filtered_ranked = [
        c
        for c in ranked
        if not _is_micro_stage_name(c.lower())
        and not _is_interface_module_name(c.lower())
    ]
    if filtered_ranked:
        ranked = filtered_ranked

    if not ranked:
        print("[WARNING] No valid top module after filtering")
        return None

    top_module = ranked[0]
    top_score = scored[0][0]
    print(f"[INFO] Selected top module: {top_module} (score: {top_score})")
    print(f"[INFO] Top 5 candidates: {[f'{c} ({s})' for s, _, c in scored[:5]]}")

    return top_module


def find_all_main_apps(
    directory: str, top_module: str, hdl_type: str = "chisel", repo_name: str = None,
    include_test_sources: bool = False,
) -> List[Tuple[int, str, str, str, str]]:
    """Find ALL existing main Apps that can generate Verilog, sorted by score.

    Returns all candidates sorted by score (highest first), including ones with
    negative scores. This allows trying multiple Apps in order until one works.

    Returns:
        List[Tuple[int, str, str, str, str]]: List of (score, file_path, main_class, app_name, instantiated_module)
    """
    scala_files = find_scala_files(directory)
    if include_test_sources:
        # A Mill build can explicitly expose a test module as its generator
        # entry point. Inspect only that authored source directory, and only
        # when the caller has confirmed the build declares a test module.
        scala_files += sorted(glob.glob(f"{directory}/src/test/scala/**/*.scala", recursive=True))

    candidates = []

    # Normalize repo name for matching
    repo_lower = (repo_name or "").lower().replace("-", "").replace("_", "")

    # Look for App objects - can instantiate any module, not just top_module
    for scala_file in scala_files:
        try:
            with open(scala_file, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()

            # Don't filter by top_module - look for ANY App that generates Verilog
            # We'll prioritize ones that reference the top module in scoring

            # Try to find object with main method or extends App
            app_match = re.search(r"object\s+(\w+)\s+extends\s+App", content)
            main_method_match = re.search(
                r"object\s+(\w+)\s*\{[^}]*def\s+main\s*\(\s*args\s*:\s*Array\[String\]\s*\)",
                content,
                re.DOTALL,
            )

            if not app_match and not main_method_match:
                continue

            if app_match:
                app_name = app_match.group(1)
                requires_args = False  # extends App typically doesn't require args
            elif main_method_match:
                app_name = main_method_match.group(1)
                # Check if the main method accesses args - search more content (2000 chars)
                main_start = main_method_match.end()
                requires_args = bool(
                    re.search(
                        r"args\s*[\(\.\[]", content[main_start : main_start + 2000]
                    )
                )
            else:
                continue

            # For SpinalHDL, look for SpinalVerilog or SpinalConfig
            if hdl_type == "spinalhdl":
                if "SpinalVerilog" in content or "SpinalConfig" in content:
                    generation = re.search(r"\b(?:generateVerilog|SpinalVerilog)\b", content)
                    direct_top_call = bool(generation and top_module and re.search(
                        rf"\b{re.escape(top_module)}\s*\(", content[generation.start():generation.start() + 3000]
                    ))
                    # Look for module instantiation - prioritize patterns near SpinalVerilog/SpinalConfig
                    # Pattern 1: SpinalVerilog{ new Module }
                    spinal_block_pattern = re.search(
                        r"Spinal(?:Verilog|Config)[^\{]*\{[^\{]*?new\s+(\w+)\s*[(\[]",
                        content,
                        re.DOTALL,
                    )

                    # Pattern 2: val x = new Module inside Spinal block (look for it later in the file)
                    # Find all "new Module(" after any Spinal call
                    spinal_pos = content.find("Spinal")
                    if spinal_pos > 0:
                        after_spinal = content[spinal_pos:]
                        val_pattern = re.search(
                            r"val\s+\w+\s*=\s*new\s+(\w+)\s*[(\[]", after_spinal
                        )
                        if val_pattern:
                            instantiated_module = val_pattern.group(1)
                        elif spinal_block_pattern:
                            instantiated_module = spinal_block_pattern.group(1)
                        else:
                            # Fallback: look for any "new" after Spinal, but skip plugins/configs
                            all_news = re.findall(r"new\s+(\w+)\s*[(\[]", after_spinal)
                            # Filter out common plugin/config names
                            plugin_names = [
                                "IBusSimplePlugin",
                                "DBusSimplePlugin",
                                "IBusCachedPlugin",
                                "DBusCachedPlugin",
                                "DecoderSimplePlugin",
                                "RegFilePlugin",
                                "IntAluPlugin",
                                "SrcPlugin",
                                "FullBarrelShifterPlugin",
                                "MulPlugin",
                                "DivPlugin",
                                "HazardSimplePlugin",
                                "DebugPlugin",
                                "BranchPlugin",
                                "CsrPlugin",
                                "YamlPlugin",
                                "DataCacheConfig",
                                "InstructionCacheConfig",
                                "CsrPluginConfig",
                                "StaticMemoryTranslatorPlugin",
                                "MemoryTranslatorPortConfig",
                            ]

                            for module_name in all_news:
                                if (
                                    module_name not in plugin_names
                                    and not module_name.endswith("Config")
                                ):
                                    instantiated_module = module_name
                                    break
                            else:
                                if not direct_top_call:
                                    continue
                                instantiated_module = top_module
                    elif spinal_block_pattern:
                        instantiated_module = spinal_block_pattern.group(1)
                    else:
                        # Fallback to first "new" in file
                        module_instantiation = re.search(
                            r"new\s+(\w+)\s*[(\[]", content
                        )
                        if not module_instantiation:
                            if not direct_top_call:
                                continue
                            instantiated_module = top_module
                        else:
                            instantiated_module = module_instantiation.group(1)

                    # Spinal generators may call the selected Component as a
                    # companion-object apply rather than `new Top(...)`.
                    # Keep this tied to a real generation call in the same
                    # source file; the frontend still verifies the output.
                    if direct_top_call:
                        instantiated_module = top_module

                    # Get package name
                    package = get_module_package(scala_file)
                    if package:
                        main_class = f"{package}.{app_name}"
                    else:
                        main_class = app_name

                    # Calculate score based on filename, content, and heuristics
                    score = 0

                    # CRITICAL: Apps that require arguments cannot be run without them
                    if requires_args:
                        score -= 50000  # Heavy penalty - basically disqualifies it

                    # IMPORTANT: Boost if it instantiates the top_module we identified
                    if instantiated_module == top_module:
                        score += 30000

                    filename_lower = os.path.basename(scala_file).lower()
                    app_name_lower = app_name.lower()
                    content_lower = content.lower()
                    instantiated_module_lower = instantiated_module.lower()

                    # CRITICAL: Heavily penalize peripheral/memory/testbench modules
                    peripheral_names = [
                        "uart",
                        "gpio",
                        "spi",
                        "i2c",
                        "timer",
                        "dma",
                        "plic",
                        "clint",
                        "memory",
                        "mem",
                        "ram",
                        "rom",
                        "cache",
                        "bram",
                    ]
                    if any(
                        periph in instantiated_module_lower
                        for periph in peripheral_names
                    ):
                        score -= 20000

                    # CRITICAL: Penalize "Sim" Apps (they require simulations/arguments)
                    if app_name_lower.endswith("sim"):
                        score -= 15000

                    # HIGHEST PRIORITY: Apps ending in "Verilog" are simple generators
                    if app_name_lower.endswith("verilog"):
                        score += 15000

                    # HIGHEST PRIORITY: Core-related Apps
                    if "core" in app_name_lower or "core" in instantiated_module_lower:
                        score += 12000

                    # HIGHEST PRIORITY: Exact repository name match
                    if repo_lower and len(repo_lower) > 2:
                        filename_normalized = filename_lower.replace("_", "").replace(
                            ".scala", ""
                        )
                        app_normalized = app_name_lower.replace("_", "")

                        if (
                            repo_lower == filename_normalized
                            or repo_lower == app_normalized
                        ):
                            score += 10000
                        elif (
                            repo_lower in filename_normalized
                            or repo_lower in app_normalized
                        ):
                            score += 8000

                    # HIGHEST PRIORITY: Wishbone bus (THE BEST simulation interface)
                    if "wishbone" in filename_lower or "wishbone" in app_name_lower:
                        score += 20000
                    if (
                        "wb" in filename_lower
                        or "_wb" in app_name_lower
                        or "wb_" in app_name_lower
                    ):
                        # Only boost for wb if it's clearly "wishbone" context
                        if "wishbone" in content_lower:
                            score += 15000

                    # HIGH PRIORITY: Cached versions (better for simulation)
                    if "cached" in filename_lower or "cached" in app_name_lower:
                        score += 2500

                    # MEDIUM PRIORITY: Top module name in filename
                    if top_module.lower() in filename_lower:
                        score += 2000

                    # MEDIUM PRIORITY: Simple/minimal configuration (core-only, no complex SoC)
                    # Penalize files with many SoC peripherals
                    soc_indicators = [
                        "uart",
                        "gpio",
                        "timer",
                        "spi",
                        "i2c",
                        "plic",
                        "clint",
                        "jtag",
                    ]
                    soc_count = sum(
                        1 for indicator in soc_indicators if indicator in content_lower
                    )

                    if soc_count == 0:
                        # No peripherals - likely core-only
                        score += 1500
                    elif soc_count <= 2:
                        # Few peripherals - minimal SoC
                        score += 500
                    else:
                        # Many peripherals - full SoC (penalize)
                        score -= 2000

                    # Check if it's a minimal config (just core + bus interface)
                    if "ibus" in content_lower and "dbus" in content_lower:
                        # Has instruction and data bus - good sign
                        score += 1000

                    # NEGATIVE: Demo/example files (usually too complex)
                    if "demo" in filename_lower or "example" in filename_lower:
                        score -= 1000

                    # NEGATIVE: Briey, Murax, etc (known full SoC implementations)
                    known_socs = ["briey", "murax", "saxon", "litex"]
                    if any(
                        soc in filename_lower or soc in app_name_lower
                        for soc in known_socs
                    ):
                        score -= 3000

                    # Boost based on references to instantiated module
                    score += content.count(instantiated_module) * 10

                    candidates.append(
                        (score, scala_file, main_class, app_name, instantiated_module)
                    )

            # For Chisel, look for ChiselStage or emitVerilog
            elif hdl_type == "chisel":
                if "ChiselStage" in content or "emitVerilog" in content:
                    # Look for ANY module instantiation
                    source_without_comments = re.sub(r"/\*.*?\*/|//[^\n]*", "", content, flags=re.DOTALL)
                    module_instantiation = re.search(r"new\s+(\w+)\s*[(\[]", source_without_comments)
                    if not module_instantiation:
                        continue

                    instantiated_module = module_instantiation.group(1)

                    package = get_module_package(scala_file)
                    if package:
                        main_class = f"{package}.{app_name}"
                    else:
                        main_class = app_name

                    score = 0

                    # CRITICAL: Apps that require arguments cannot be run without them
                    if requires_args:
                        score -= 50000  # Heavy penalty - basically disqualifies it

                    # IMPORTANT: Boost if it instantiates the top_module we identified
                    if instantiated_module == top_module:
                        score += 5000

                    filename_lower = os.path.basename(scala_file).lower()
                    app_name_lower = app_name.lower()

                    # Repository name match
                    if repo_lower and len(repo_lower) > 2:
                        filename_normalized = filename_lower.replace("_", "").replace(
                            ".scala", ""
                        )
                        if (
                            repo_lower == filename_normalized
                            or repo_lower == app_name_lower
                        ):
                            score += 10000
                        elif (
                            repo_lower in filename_normalized
                            or repo_lower in app_name_lower
                        ):
                            score += 8000

                    # Top module name match
                    if top_module.lower() in filename_lower:
                        score += 2000

                    score += content.count(instantiated_module) * 10

                    candidates.append(
                        (score, scala_file, main_class, app_name, instantiated_module)
                    )

        except Exception as e:
            continue

    if hdl_type == "chisel":
        # Older Chisel projects use Driver.execute, while some current Apps
        # pass a zero-argument `new Core` without parentheses. The main scan
        # above misses these forms and reads only the first App in a file.
        # Add source-owned entry points not already recognized by the main
        # scan, including a second App in the same source file.
        recognized_apps = {(path, main_class) for _, path, main_class, _, _ in candidates}
        for scala_file in scala_files:
            try:
                source = Path(scala_file).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            source = re.sub(r"/\*.*?\*/|//[^\n]*", "", source, flags=re.DOTALL)
            objects = list(re.finditer(r"\bobject\s+(\w+)\b", source))
            package = get_module_package(scala_file)
            for index, match in enumerate(objects):
                body = source[match.start():objects[index + 1].start() if index + 1 < len(objects) else len(source)]
                header = body[:min(len(body), 400)]
                if not (re.search(r"^object\s+\w+\s+extends\s+App\b", header)
                        or re.search(r"\bdef\s+main\s*\(\s*args\s*:\s*Array\[String\]", header)):
                    continue
                if not re.search(r"\b(?:chisel3\.)?Driver\.execute\s*\(|\bemit(?:SystemVerilogFile|Verilog)\s*\(", body):
                    continue
                instantiated = re.findall(r"\bnew\s+([A-Za-z_]\w*)\b", body)
                instantiated = [name for name in instantiated if name not in {"ChiselStage", "File"}]
                if not instantiated:
                    continue
                top = top_module if top_module in instantiated else instantiated[-1]
                app_name = match.group(1)
                main_class = f"{package}.{app_name}" if package else app_name
                if (scala_file, main_class) in recognized_apps:
                    continue
                score = 30000 if top == top_module else 100
                variant_tokens = [part.lower() for part in re.split(r"[-_]", repo_name or "") if len(part) > 3]
                source_parts = [part.lower() for part in Path(scala_file).parts]
                if any(token in part for token in variant_tokens for part in source_parts):
                    score += 5000
                candidates.append((score, scala_file, main_class, app_name, top))

    if not candidates:
        return []

    # Sort by score (highest first) but return ALL candidates
    candidates.sort(reverse=True, key=lambda x: x[0])

    print(f"[INFO] Found {len(candidates)} App candidates:")
    for idx, (score, file, main_class, app_name, inst_module) in enumerate(
        candidates[:10]
    ):  # Show top 10
        print(f"  {idx+1}. {app_name} -> {inst_module} (score: {score})")

    return candidates


def _app_belongs_to_build_project(app_path: str, build_file: str) -> bool:
    """Exclude generator Apps owned by nested dependency builds."""
    project_root = Path(build_file).resolve().parent
    app = Path(app_path).resolve()
    if not app.is_relative_to(project_root):
        return False
    for parent in app.parents:
        if parent == project_root:
            return True
        if any((parent / name).is_file() for name in ("build.sbt", "build.sc", "build.mill")):
            return False
    return False


def find_existing_main_app(
    directory: str, top_module: str, hdl_type: str = "chisel", repo_name: str = None
) -> Optional[Tuple[str, str, str]]:
    """Find existing main App file that instantiates any module.

    Searches for:
    - Chisel: object X extends App with ChiselStage or emitVerilog
    - SpinalHDL: object X extends App with SpinalVerilog or SpinalConfig
    - SpinalHDL: object X with def main(args: Array[String])

    Prioritizes Apps that:
    1. Don't require command-line arguments (heavily penalized otherwise)
    2. Match repository name (highest priority)
    3. Contain "wishbone" (common bus interface)
    4. Appear to be core-only (minimal SoC peripherals)
    5. Are marked as "ForSim" or similar

    Args:
        directory (str): Root directory to search
        top_module (str): Name of the top module (used for prioritization)
        hdl_type (str): 'chisel' or 'spinalhdl'
        repo_name (str): Repository name for matching

    Returns:
        Optional[Tuple[str, str, str]]: (file_path, main_class_name, instantiated_module) or None
    """
    scala_files = find_scala_files(directory)

    candidates = []

    # Normalize repo name for matching
    repo_lower = (repo_name or "").lower().replace("-", "").replace("_", "")

    # Look for App objects - can instantiate any module, not just top_module
    for scala_file in scala_files:
        try:
            with open(scala_file, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()

            # Don't filter by top_module - look for ANY App that generates Verilog
            # We'll prioritize ones that reference the top module in scoring

            # Try to find object with main method or extends App
            app_match = re.search(r"object\s+(\w+)\s+extends\s+App", content)
            main_method_match = re.search(
                r"object\s+(\w+)\s*\{[^}]*def\s+main\s*\(\s*args\s*:\s*Array\[String\]\s*\)",
                content,
                re.DOTALL,
            )

            if not app_match and not main_method_match:
                continue

            if app_match:
                app_name = app_match.group(1)
                requires_args = False  # extends App typically doesn't require args
            elif main_method_match:
                app_name = main_method_match.group(1)
                # Check if the main method accesses args
                # Look for args( or args. in the rest of the file
                main_start = main_method_match.end()
                # Search a larger portion to catch args usage (comments can delay it)
                remaining_content = content[main_start : main_start + 2000]
                requires_args = bool(re.search(r"args\s*[\(\.\[]", remaining_content))
            else:
                continue

            # For SpinalHDL, look for SpinalVerilog or SpinalConfig
            if hdl_type == "spinalhdl":
                if "SpinalVerilog" in content or "SpinalConfig" in content:
                    # Look for ANY module instantiation pattern: new ModuleName(
                    module_instantiation = re.search(r"new\s+(\w+)\s*[(\[]", content)
                    if not module_instantiation:
                        continue

                    instantiated_module = module_instantiation.group(1)

                    # Get package name
                    package = get_module_package(scala_file)
                    if package:
                        main_class = f"{package}.{app_name}"
                    else:
                        main_class = app_name

                    # Calculate score based on filename, content, and heuristics
                    score = 0

                    # CRITICAL: Apps that require arguments cannot be run without them
                    if requires_args:
                        score -= 50000  # Heavy penalty - basically disqualifies it

                    # IMPORTANT: Boost if it instantiates the top_module we identified
                    if instantiated_module == top_module:
                        score += 5000

                    filename_lower = os.path.basename(scala_file).lower()
                    app_name_lower = app_name.lower()
                    content_lower = content.lower()

                    # HIGHEST PRIORITY: Exact repository name match
                    if repo_lower and len(repo_lower) > 2:
                        filename_normalized = filename_lower.replace("_", "").replace(
                            ".scala", ""
                        )
                        app_normalized = app_name_lower.replace("_", "")

                        if (
                            repo_lower == filename_normalized
                            or repo_lower == app_normalized
                        ):
                            score += 10000
                        elif (
                            repo_lower in filename_normalized
                            or repo_lower in app_normalized
                        ):
                            score += 8000

                    # HIGH PRIORITY: Wishbone bus (common simulation interface)
                    if "wishbone" in filename_lower or "wishbone" in app_name_lower:
                        score += 5000
                    if (
                        "wb" in filename_lower
                        or "_wb" in app_name_lower
                        or "wb_" in app_name_lower
                    ):
                        # Only boost for wb if it's clearly "wishbone" context
                        if "wishbone" in content_lower:
                            score += 4000

                    # HIGH PRIORITY: Simulation-specific (ForSim, Sim, Testbench)
                    if "forsim" in app_name_lower or "sim" in app_name_lower:
                        score += 3000

                    # HIGH PRIORITY: Cached versions (better for simulation)
                    if "cached" in filename_lower or "cached" in app_name_lower:
                        score += 2500

                    # MEDIUM PRIORITY: Top module name in filename
                    if top_module.lower() in filename_lower:
                        score += 2000

                    # MEDIUM PRIORITY: Simple/minimal configuration (core-only, no complex SoC)
                    # Penalize files with many SoC peripherals
                    soc_indicators = [
                        "uart",
                        "gpio",
                        "timer",
                        "spi",
                        "i2c",
                        "plic",
                        "clint",
                        "jtag",
                    ]
                    soc_count = sum(
                        1 for indicator in soc_indicators if indicator in content_lower
                    )

                    if soc_count == 0:
                        # No peripherals - likely core-only
                        score += 1500
                    elif soc_count <= 2:
                        # Few peripherals - minimal SoC
                        score += 500
                    else:
                        # Many peripherals - full SoC (penalize)
                        score -= 2000

                    # Check if it's a minimal config (just core + bus interface)
                    if "ibus" in content_lower and "dbus" in content_lower:
                        # Has instruction and data bus - good sign
                        score += 1000

                    # NEGATIVE: Demo/example files (usually too complex)
                    if "demo" in filename_lower or "example" in filename_lower:
                        score -= 1000

                    # NEGATIVE: Briey, Murax, etc (known full SoC implementations)
                    known_socs = ["briey", "murax", "saxon", "litex"]
                    if any(
                        soc in filename_lower or soc in app_name_lower
                        for soc in known_socs
                    ):
                        score -= 3000

                    # Boost based on references to instantiated module
                    score += content.count(instantiated_module) * 10

                    candidates.append(
                        (score, scala_file, main_class, app_name, instantiated_module)
                    )

            # For Chisel, look for ChiselStage or emitVerilog
            elif hdl_type == "chisel":
                if "ChiselStage" in content or "emitVerilog" in content:
                    # Look for ANY module instantiation
                    module_instantiation = re.search(r"new\s+(\w+)\s*[(\[]", content)
                    if not module_instantiation:
                        continue

                    instantiated_module = module_instantiation.group(1)

                    package = get_module_package(scala_file)
                    if package:
                        main_class = f"{package}.{app_name}"
                    else:
                        main_class = app_name

                    score = 0

                    # CRITICAL: Apps that require arguments cannot be run without them
                    if requires_args:
                        score -= 50000  # Heavy penalty - basically disqualifies it

                    # IMPORTANT: Boost if it instantiates the top_module we identified
                    if instantiated_module == top_module:
                        score += 5000

                    filename_lower = os.path.basename(scala_file).lower()
                    app_name_lower = app_name.lower()

                    # Repository name match
                    if repo_lower and len(repo_lower) > 2:
                        filename_normalized = filename_lower.replace("_", "").replace(
                            ".scala", ""
                        )
                        if (
                            repo_lower == filename_normalized
                            or repo_lower == app_name_lower
                        ):
                            score += 10000
                        elif (
                            repo_lower in filename_normalized
                            or repo_lower in app_name_lower
                        ):
                            score += 8000

                    # Top module name match
                    if top_module.lower() in filename_lower:
                        score += 2000

                    score += content.count(instantiated_module) * 10

                    candidates.append(
                        (score, scala_file, main_class, app_name, instantiated_module)
                    )

        except Exception as e:
            continue

    if not candidates:
        return None

    # Sort by score and return the best match
    candidates.sort(reverse=True, key=lambda x: x[0])
    best_match = candidates[0]

    # If the best candidate requires arguments (negative score), try to find one without
    if best_match[0] < 0:
        print(
            f"[WARNING] Best App candidate requires arguments (score: {best_match[0]})"
        )
        print(f"[WARNING] Looking for Apps that don't require arguments...")
        # Look for any candidate with positive score
        for candidate in candidates:
            if candidate[0] > 0:
                best_match = candidate
                print(
                    f"[INFO] Found alternative App without arguments: {candidate[3]} (score: {candidate[0]})"
                )
                break
        else:
            # No candidates with positive score - return None to generate our own
            print(
                f"[WARNING] All App candidates require arguments - will generate new main App"
            )
            return None

    print(f"[INFO] Found existing main App: {best_match[1]}")
    print(f"[INFO] Main class: {best_match[2]}")
    print(f"[INFO] App name: {best_match[3]} (score: {best_match[0]})")
    print(f"[INFO] Instantiates module: {best_match[4]}")

    # Show top candidates for debugging
    if len(candidates) > 1:
        print(f"[INFO] Other candidates:")
        for score, file, main_class, app_name, inst_module in candidates[
            1 : min(5, len(candidates))
        ]:
            print(
                f"  - {app_name} -> {inst_module} ({os.path.basename(file)}) - score: {score}"
            )

    # Return file, main_class, and instantiated_module
    return best_match[1], best_match[2], best_match[4]


def get_module_package(file_path: str) -> Optional[str]:
    """Extract package name from a Scala file.

    Args:
        file_path (str): Path to Scala file

    Returns:
        Optional[str]: Package name, or None if not found
    """
    try:
        with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()

        # Find package declaration
        package_match = re.search(r"^\s*package\s+([\w.]+)", content, re.MULTILINE)
        if package_match:
            return package_match.group(1)
    except Exception:
        pass

    return None


def detect_hdl_type(directory: str, build_sbt_path: str = None) -> str:
    """Detect whether the project uses Chisel or SpinalHDL.

    Args:
        directory (str): Root directory of the project
        build_sbt_path (str): Optional path to build.sbt

    Returns:
        str: Either 'chisel' or 'spinalhdl'
    """
    # First check build.sbt if provided
    if build_sbt_path and os.path.exists(build_sbt_path):
        try:
            with open(build_sbt_path, "r", encoding="utf-8") as f:
                content = f.read()

            # Check for SpinalHDL dependencies
            if "spinalhdl-core" in content or "spinalhdl-lib" in content:
                return "spinalhdl"

            # Check for Chisel dependencies
            if "chisel3" in content or '"chisel"' in content:
                return "chisel"
        except Exception:
            pass

    # Search all build.sbt files if not found
    build_sbt_files = glob.glob(f"{directory}/**/build.sbt", recursive=True)
    for build_file in build_sbt_files:
        try:
            with open(build_file, "r", encoding="utf-8") as f:
                content = f.read()

            if "spinalhdl-core" in content or "spinalhdl-lib" in content:
                return "spinalhdl"

            if "chisel3" in content or '"chisel"' in content:
                return "chisel"
        except Exception:
            pass

    # Default to chisel if can't determine
    print("[WARNING] Could not determine HDL type from build.sbt, defaulting to Chisel")
    return "chisel"


def generate_main_app(
    directory: str,
    top_module: str,
    modules: List[Tuple[str, str]] = None,
    hdl_type: str = "chisel",
) -> str:
    """Generate or modify main App file to call the top module.

    Tries to place the main App in an appropriate location:
    1. If top module has a package, use that package
    2. If there's an existing src/main/scala structure, use it
    3. Otherwise create in a 'generated' package

    Args:
        directory (str): Root directory of the project
        top_module (str): Name of the top module to instantiate
        modules (List[Tuple[str, str]]): Optional list of (module_name, file_path)
        hdl_type (str): Either 'chisel' or 'spinalhdl'

    Returns:
        str: Path to the generated main App file
    """
    # Check if main App already exists
    existing_app = find_existing_main_app(directory, top_module)
    if existing_app:
        # Return just the file path (generate_main_app doesn't need the rest)
        app_path = existing_app[0] if isinstance(existing_app, tuple) else existing_app
        print(f"[INFO] Found existing main App: {app_path}")
        return app_path

    # Determine package name and location
    package_name = "generated"
    base_src_dir = os.path.join(directory, "src", "main", "scala")
    top_module_package = None

    # If we know where the top module is, try to use its package
    if modules:
        module_to_file = {name: path for name, path in modules}
        if top_module in module_to_file:
            top_module_file = module_to_file[top_module]
            top_module_package = get_module_package(top_module_file)

            if top_module_package:
                package_name = top_module_package
                print(f"[INFO] Using top module's package: {package_name}")

                # Find the base src/main/scala directory by walking up from module file
                current = os.path.dirname(top_module_file)
                while current.startswith(directory):
                    if current.endswith(os.path.join("src", "main", "scala")):
                        base_src_dir = current
                        break
                    parent = os.path.dirname(current)
                    if parent == current:
                        break
                    current = parent

    # Create directory structure
    package_path = package_name.replace(".", os.sep)
    main_dir = os.path.join(base_src_dir, package_path)
    os.makedirs(main_dir, exist_ok=True)

    # Generate main App file
    app_file = os.path.join(main_dir, "GenerateVerilog.scala")

    # Generate appropriate content based on HDL type
    if hdl_type == "spinalhdl":
        # SpinalHDL version
        import_statement = ""
        if top_module_package and package_name != top_module_package:
            import_statement = f"\nimport {top_module_package}.{top_module}"

        app_content = f"""package {package_name}

import spinal.core._
import spinal.core.sim._
{import_statement}

object GenerateVerilog extends App {{
  // Generate Verilog for the top module: {top_module}
  SpinalConfig(
    targetDirectory = "generated"
  ).generateVerilog(new {top_module}())
}}
"""
    else:
        # Chisel version
        import_statement = ""
        if package_name != "generated":
            # If using the same package as top module, no import needed
            # But we'll include it anyway for clarity
            import_statement = f"\n// Top module is in package {package_name}"

        app_content = f"""package {package_name}

import chisel3._
import chisel3.stage.{{ChiselStage, ChiselGeneratorAnnotation}}{import_statement}

object GenerateVerilog extends App {{
  // Generate Verilog for the top module: {top_module}
  (new ChiselStage).execute(
    Array("--target-dir", "generated"),
    Seq(ChiselGeneratorAnnotation(() => new {top_module}()))
  )
}}
"""

    with open(app_file, "w", encoding="utf-8") as f:
        f.write(app_content)

    print(f"[INFO] Generated main App: {app_file}")
    print(f"[INFO] HDL type: {hdl_type}")
    print(f"[INFO] Package: {package_name}")
    return app_file


def find_build_file(
    directory: str, top_module: str = None, modules: List[Tuple[str, str]] = None,
    available_build_tools: set[str] | None = None,
) -> Optional[Tuple[str, str]]:
    """Find build file (build.sbt or build.sc) in the project.

    Supports both SBT and Mill build systems.

    Args:
        directory (str): Root directory of the project
        top_module (str): Optional top module name to search for
        modules (List[Tuple[str, str]]): Optional list of (module_name, file_path) to locate top module

    Returns:
        Optional[Tuple[str, str]]: Tuple of (build_file_path, build_tool) where build_tool is 'sbt' or 'mill'
    """
    # First check for Mill (build.sc)
    mill_files = glob.glob(f"{directory}/**/build.sc", recursive=True)
    mill_files += glob.glob(f"{directory}/**/build.mill", recursive=True)

    # Then check for SBT (build.sbt)
    sbt_files = glob.glob(f"{directory}/**/build.sbt", recursive=True)

    # Prefer root-level build files
    root_mill = os.path.join(directory, "build.sc")
    root_mill_new = os.path.join(directory, "build.mill")
    root_sbt = os.path.join(directory, "build.sbt")

    # A trusted pinned host profile may support only one of two source-owned
    # root builds. Never prefer an unavailable build or an unrelated nested
    # dependency's build file over the supported root build.
    root_mill_candidate = root_mill_new if os.path.isfile(root_mill_new) else root_mill
    if available_build_tools is not None:
        if "sbt" in available_build_tools and "mill" not in available_build_tools and os.path.isfile(root_sbt):
            return (root_sbt, "sbt")
        if "mill" in available_build_tools and "sbt" not in available_build_tools and os.path.isfile(root_mill_candidate):
            return (root_mill_candidate, "mill")

    # A source-owned version pin resolves an otherwise ambiguous dual-build
    # checkout. An unpinned build.sc is not evidence to override pinned SBT.
    if (os.path.isfile(root_sbt) and os.path.isfile(root_mill)
            and os.path.isfile(os.path.join(directory, "project", "build.properties"))
            and not os.path.isfile(os.path.join(directory, ".mill-version"))):
        return (root_sbt, "sbt")

    # Strategy 1: Check for Mill first when it is the sole or pinned build.
    if os.path.exists(root_mill_new):
        return (root_mill_new, "mill")
    if os.path.exists(root_mill):
        print(f"[INFO] Found Mill build file: {root_mill}")
        return (root_mill, "mill")

    # Strategy 2: Look for SBT
    if os.path.exists(root_sbt):
        print(f"[INFO] Found SBT build file: {root_sbt}")
        return (root_sbt, "sbt")

    # Strategy 3: If we know the top module location, find nearest build file
    if top_module and modules:
        module_to_file = {name: path for name, path in modules}
        if top_module in module_to_file:
            top_module_file = module_to_file[top_module]

            # Walk up from the module file to find build.sbt or build.sc
            current_dir = os.path.dirname(top_module_file)
            while current_dir.startswith(directory):
                candidate_mill = os.path.join(current_dir, "build.sc")
                candidate_sbt = os.path.join(current_dir, "build.sbt")

                if os.path.exists(candidate_mill):
                    print(f"[INFO] Found build.sc near top module: {candidate_mill}")
                    return (candidate_mill, "mill")

                if os.path.exists(candidate_sbt):
                    print(f"[INFO] Found build.sbt near top module: {candidate_sbt}")
                    return (candidate_sbt, "sbt")

                # Move up one directory
                parent_dir = os.path.dirname(current_dir)
                if parent_dir == current_dir:  # Reached root
                    break
                current_dir = parent_dir

    # With a pinned host profile, a build file inside an unrelated dependency
    # is insufficient evidence for the selected repository's entry point.
    if available_build_tools is not None:
        return None

    if mill_files:
        print(f"[INFO] Found Mill build file: {mill_files[0]}")
        return (mill_files[0], "mill")

    # Strategy 4: Multiple build files - analyze them
    if sbt_files:
        if len(sbt_files) == 1:
            return (sbt_files[0], "sbt")

        print(f"[INFO] Found {len(sbt_files)} build.sbt files")

        # If top module is specified, search for it in build files
        if top_module:
            for build_file in sbt_files:
                try:
                    with open(build_file, "r", encoding="utf-8", errors="ignore") as f:
                        content = f.read()
                        if top_module in content:
                            print(
                                f"[INFO] Found build.sbt referencing top module: {build_file}"
                            )
                            return (build_file, "sbt")
                except Exception:
                    continue

        # Prefer build.sbt with Chisel dependencies
        for build_file in sbt_files:
            try:
                with open(build_file, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()
                    if "chisel" in content.lower():
                        print(
                            f"[INFO] Found build.sbt with Chisel dependencies: {build_file}"
                        )
                        return (build_file, "sbt")
            except Exception:
                continue

        # Fallback: return the first one found
        print(f"[INFO] Using first build.sbt found: {sbt_files[0]}")
        return (sbt_files[0], "sbt")

    return None


def generated_rtl_closure(files: List[str], top_module: str) -> List[str]:
    """Select an emitted module's ordered dependency closure, or return no claim.

    Duplicate declarations make the selected top ambiguous. The caller still
    validates the resulting closure with the actual HDL frontend.
    """
    from processor_discover.sources.file_manager import analyze_file_dependencies
    from processor_discover.sources.graph import find_module_instances

    declarations: dict[str, str] = {}
    for path in files:
        source = Path(path)
        if not source.is_file() or source.is_symlink():
            return []
        for name in re.findall(r"(?m)^\s*module\s+(\w+)",
                               source.read_text(encoding="utf-8", errors="replace")):
            if name in declarations and declarations[name] != path:
                return []
            declarations[name] = path
    if top_module not in declarations:
        return []
    needed: set[str] = set()
    pending = [top_module]
    while pending:
        name = pending.pop()
        if name in needed:
            continue
        needed.add(name)
        selected_file = declarations.get(name)
        if selected_file:
            source = Path(selected_file).read_text(encoding="utf-8", errors="replace")
            # The older dependency scanner stops at the first ')' in a
            # parameterized instance. Generated black boxes often use nested
            # parameter expressions, so resolve instances against the known
            # emitted declarations with the balanced-parenthesis scanner.
            dependencies = analyze_file_dependencies(selected_file)
            dependencies.update(find_module_instances(source, list(declarations)))
            pending.extend(sorted(dependencies - needed))
    selected = {declarations[name] for name in needed if name in declarations}
    return [path for path in files if path in selected]


def configure_build_file(
    directory: str, top_module: str = None, modules: List[Tuple[str, str]] = None,
    available_build_tools: set[str] | None = None, allow_create: bool = True,
) -> Tuple[str, str] | None:
    """Ensure build file (build.sbt or build.sc) is properly configured for Verilog generation.

    In multi-module projects, finds the build file that corresponds to the top module.
    If no suitable build file exists, creates one near the top module or at the root.

    Args:
        directory (str): Root directory of the project
        top_module (str): Optional top module name
        modules (List[Tuple[str, str]]): Optional list of (module_name, file_path)

    Returns:
        Tuple[str, str]: Tuple of (build_file_path, build_tool) where build_tool is 'sbt' or 'mill'
    """
    build_result = find_build_file(directory, top_module, modules, available_build_tools)

    if build_result:
        return build_result
    if not allow_create:
        return None

    # No build file found - create build.sbt (default to SBT for now)
    # TODO: Could detect Mill preference if certain conditions are met
    print("[INFO] No build file found, creating build.sbt")

    # Determine where to create build.sbt
    # If we know the top module location, create it near the module
    build_dir = directory

    if top_module and modules:
        module_to_file = {name: path for name, path in modules}
        if top_module in module_to_file:
            top_module_file = module_to_file[top_module]
            # Find the src/main/scala directory or closest parent
            current = os.path.dirname(top_module_file)

            # Walk up to find src directory or project root
            while current.startswith(directory):
                if os.path.basename(current) == "scala":
                    # Go up to 'main', then 'src', then the project dir
                    parent = os.path.dirname(current)
                    if os.path.basename(parent) == "main":
                        grandparent = os.path.dirname(parent)
                        if os.path.basename(grandparent) == "src":
                            build_dir = os.path.dirname(grandparent)
                            break

                parent_dir = os.path.dirname(current)
                if parent_dir == current:
                    break
                current = parent_dir

    # Create build.sbt
    build_sbt = os.path.join(build_dir, "build.sbt")

    build_content = """name := "chisel-processor"

version := "0.1"

scalaVersion := "2.13.10"

libraryDependencies ++= Seq(
  "edu.berkeley.cs" %% "chisel3" % "3.6.0",
  "edu.berkeley.cs" %% "chiseltest" % "0.6.0" % "test"
)

scalacOptions ++= Seq(
  "-deprecation",
  "-feature",
  "-unchecked",
  "-language:reflectiveCalls"
)
"""

    with open(build_sbt, "w", encoding="utf-8") as f:
        f.write(build_content)

    print(f"[INFO] Created build.sbt: {build_sbt}")

    return (build_sbt, "sbt")


def emit_verilog(
    directory: str,
    main_app: str,
    timeout: int = 300,
    main_class_override: str = None,
    build_tool: str = "sbt",
    invocation_evidence: List[Dict[str, Any]] | None = None,
    repo_root: str | None = None,
    context=None,
    execution_runner=None,
    make_vars: dict[str, str] | None = None,
    mill_interactive: bool = False,
    selected_top: str | None = None,
    pinned_tools: bool = False,
) -> Tuple[bool, str, str]:
    """Run SBT or Mill to emit Verilog from the main App.

    Args:
        directory (str): Root directory of the project
        main_app (str): Path to the main App file
        timeout (int): Timeout in seconds for build tool execution
        main_class_override (str): Optional main class name (package.ClassName)
        build_tool (str): Build tool to use ('sbt' or 'mill')
        invocation_evidence: Optional list to append one evidence dict per attempt.
        repo_root: Optional repository root for relative input-file paths.

    Returns:
        Tuple[bool, str, str]: (success, verilog_file_path, log_output)
    """
    import subprocess
    import time

    # Use override if provided, otherwise extract from file
    if build_tool == "make":
        main_class = "verilog"
    elif main_class_override:
        main_class = main_class_override
    else:
        # Extract the main class name from the App file
        main_class = None
        try:
            with open(main_app, "r", encoding="utf-8") as f:
                content = f.read()

            # Find object name that extends App
            match = re.search(r"object\s+(\w+)\s+extends\s+App", content)
            if match:
                main_class = match.group(1)

            # Find package name
            package_match = re.search(r"package\s+([\w.]+)", content)
            if package_match:
                package_name = package_match.group(1)
                main_class = f"{package_name}.{main_class}"

        except Exception as e:
            print(f"[ERROR] Failed to parse main App file: {e}")
            return False, "", ""

    if not main_class:
        print("[ERROR] Could not determine main class name")
        return False, "", ""

    # Construct the appropriate command for the build tool
    if build_tool == "make":
        command_name = "make"
        argv = ["verilog", *(f"{name}={value}" for name, value in (make_vars or {}).items())]
    elif build_tool == "mill":
        # Mill command: mill <module>.runMain package.ClassName
        # Try to detect the module name from build.sc
        mill_module = "design"  # Default

        # Try to find build.sc and parse module name
        build_sc = next((os.path.join(directory, name) for name in ("build.sc", "build.mill")
                         if os.path.isfile(os.path.join(directory, name))), None)
        if build_sc and os.path.isfile(build_sc):
            try:
                with open(build_sc, "r", encoding="utf-8") as f:
                    content = f.read()

                # Find all modules that extend appropriate base classes
                module_matches = re.findall(r"object\s+(\w+)\s+extends\s+\w+", content)
                if module_matches:
                    # A project source directory matching a declared Mill object
                    # is stronger evidence than a generic 'design' name.
                    source_parts = Path(main_app).relative_to(directory).parts if Path(main_app).is_relative_to(directory) else ()
                    if source_parts[:3] == ("src", "test", "scala") and len(source_parts) > 3:
                        matching_parts = [source_parts[3]] if source_parts[3] in module_matches else []
                    else:
                        matching_parts = [part for part in source_parts if part in module_matches]
                    if matching_parts:
                        mill_module = matching_parts[0]
                    else:
                        # Prefer common generator module names when no source
                        # directory identifies the Mill module.
                        for preferred in ["generator", "design", "main"]:
                            if preferred in module_matches:
                                mill_module = preferred
                                break
                        else:
                            mill_module = module_matches[-1]
                    print(f"[INFO] Detected Mill module: {mill_module}")
            except Exception as e:
                print(f"[WARNING] Could not parse build.sc: {e}")

        mill_target = f"{mill_module}.runMain"
        if build_sc and "/src/test/scala/" in str(Path(main_app).resolve()):
            # A source-owned Mill Cross module may expose its generator in
            # the test source set. Derive the target from the build declaration
            # and the App's source directory; never guess a cross value.
            source_parts = Path(main_app).resolve().relative_to(Path(directory).resolve()).parts
            source_module = source_parts[3] if len(source_parts) > 3 and source_parts[:3] == ("src", "test", "scala") else None
            if source_module == mill_module:
                cross = re.search(
                    rf"\bobject\s+{re.escape(mill_module)}\s+extends\s+Cross\[[^]]+\]\(\s*\"([A-Za-z0-9_-]+)\"\s*\)",
                    content,
                )
                if cross and re.search(r"\bobject\s+test\s+extends\s+\w*ModuleTests\b", content):
                    mill_target = f"{mill_module}[{cross.group(1)}].test.runMain"
        command_name = "mill"
        argv = (["-i"] if mill_interactive else []) + [mill_target, main_class]
        app_source = Path(main_app).read_text(encoding="utf-8", errors="replace")
        app_source = re.sub(r"/\*.*?\*/|//[^\n]*", "", app_source, flags=re.DOTALL)
        if re.search(r"\bemitSystemVerilogFile\s*\(", app_source):
            argv += ["--target-dir", "generated", "--split-verilog"]
        print(f"[INFO] Running Mill to generate Verilog (main class: {main_class})...")
    else:
        # SBT command: sbt "runMain package.ClassName"
        command_name = "sbt"
        argv = [f"runMain {main_class}"]
        build_sbt = Path(directory) / "build.sbt"
        if build_sbt.is_file():
            build_text = build_sbt.read_text(encoding="utf-8", errors="replace")
            app = Path(main_app).resolve()
            projects = []
            for project, source_dir in re.findall(
                r'lazy\s+val\s+(\w+)\s*=\s*\(\s*project\s+in\s+file\(\s*"([^"]+)"\s*\)\s*\)',
                build_text,
            ):
                project_root = (Path(directory) / source_dir).resolve()
                if (project_root != Path(directory).resolve() and app.is_relative_to(project_root)):
                    projects.append((len(project_root.parts), project))
            if projects:
                argv.insert(0, f"project {max(projects)[1]}")
        # A coordinator-pinned JDK is an effective build input. Keep it in
        # the inner argv so the saved command replays with the same runtime.
        java_home = None if pinned_tools else os.environ.get("DISCOVER_CHISEL_JAVA_HOME")
        if java_home:
            argv = ["-java-home", java_home, *argv]
        print(f"[INFO] Running SBT to generate Verilog (main class: {main_class})...")

    def _record(evidence_list, command_name, argv, cwd, raw_log, exit_code, outcome, reason, input_files):
        """Append one evidence dict to the optional sink."""
        evidence_list.append({
            "command": command_name,
            "argv": argv,
            "cwd": cwd,
            "input_files": list(input_files),
            "raw_log": raw_log,
            "exit_code": exit_code,
            "outcome": outcome,
            "reason": reason,
        })

    # Determine input file path relative to repo_root or directory
    main_app_path = main_app if os.path.isabs(main_app) else os.path.join(directory, main_app)
    input_rel = os.path.relpath(main_app_path, repo_root or directory).replace(os.sep, "/")
    input_files = [input_rel]
    if source_owned_noop_home(Path(repo_root or directory), Path(directory)) is not None:
        input_files.append("env.sh")
    build_inputs = [Path(directory) / ("Makefile" if build_tool == "make" else
                                       ("build.mill" if (Path(directory) / "build.mill").is_file() else "build.sc")
                                       if build_tool == "mill" else "build.sbt")]
    if build_tool == "sbt":
        build_inputs.append(Path(directory) / "project" / "build.properties")
    for build_input in build_inputs:
        if build_input.is_file():
            relative = os.path.relpath(build_input, repo_root or directory).replace(os.sep, "/")
            if relative not in input_files:
                input_files.append(relative)

    full_argv = [command_name] + argv
    remaining = context.remaining() if context else None
    if context is not None and (remaining == 0 or context.stop_reason in {"run_timeout", "command_timeout", "output_limit", "interrupted"}):
        stop_message = f"{context.stop_reason} stopped generation before launch"
        if invocation_evidence is not None:
            _record(invocation_evidence, command_name, full_argv, directory,
                    "", None, "skipped", stop_message, input_files)
        return False, "", stop_message
    effective_timeout = timeout if remaining is None else min(timeout, remaining)
    run_budget_limited = remaining is not None and remaining <= timeout
    if execution_runner is not None:
        try:
            result = execution_runner(full_argv, directory, effective_timeout)
            effective_argv = getattr(result, "effective_argv", full_argv)
            log_output = result.output.decode("utf-8", errors="replace")
            outcome = result.outcome if result.sandbox_started or result.outcome == "unavailable" else "blocked"
            if context is not None and outcome in {"timeout", "output_limit"}:
                context.stop_reason = "run_timeout" if run_budget_limited and outcome == "timeout" else outcome
            if invocation_evidence is not None:
                _record(invocation_evidence, command_name, effective_argv, directory,
                        log_output, result.exit_code, outcome,
                        "generation command completed" if outcome == "success" else f"{command_name} {outcome}", input_files)
                invocation_evidence[-1].update(
                    isolation_mode="bubblewrap" if result.sandbox_started else
                                   ("not_started" if outcome == "unavailable" else "blocked"),
                    sandbox_started=result.sandbox_started,
                    elapsed_seconds=result.elapsed_seconds if result.sandbox_started else None,
                    output_bytes_seen=result.output_bytes_seen,
                    output_limit_bytes=1024 * 1024,
                    output_truncated=outcome == "output_limit",
                )
                if getattr(result, "artifact_digests", None):
                    invocation_evidence[-1]["artifact_digests"] = dict(result.artifact_digests)
            if outcome != "success":
                return False, "", log_output
            locations = [directory] + [os.path.join(directory, name) for name in
                                       ("rtl", "generated", "build", "verilog", "target")]
            if hasattr(result, "generated_paths"):
                candidates = list(result.generated_paths)
            else:
                candidates = [path for location in locations for suffix in ("*.v", "*.sv")
                              for path in glob.glob(os.path.join(location, "**", suffix), recursive=True)
                              if os.path.isfile(path) and not os.path.islink(path)]
            candidates = list(dict.fromkeys(candidates))
            candidates.sort(key=lambda path: os.path.relpath(path, repo_root or directory))
            if selected_top:
                selected = generated_rtl_closure(candidates, selected_top)
                if selected and set(selected) != set(candidates):
                    if invocation_evidence is not None and invocation_evidence:
                        invocation_evidence[-1]["all_generated_files"] = [
                            os.path.relpath(path, repo_root or directory).replace(os.sep, "/")
                            for path in candidates]
                    candidates = selected
            if candidates and invocation_evidence is not None and invocation_evidence:
                invocation_evidence[-1]["generated_files"] = [
                    os.path.relpath(path, repo_root or directory).replace(os.sep, "/")
                    for path in candidates
                ]
            return (True, candidates[0], log_output) if candidates else (False, "", log_output)
        except Exception as exc:
            if invocation_evidence is not None:
                _record(invocation_evidence, command_name, full_argv, directory,
                        "", None, "blocked", str(exc), input_files)
                invocation_evidence[-1]["isolation_mode"] = "blocked"
            return False, "", str(exc)
    try:
        result = subprocess.run(
            full_argv,
            cwd=directory,
            capture_output=True,
            text=True,
            timeout=effective_timeout,
        )

        log_output = (result.stdout or "") + (result.stderr or "")
        if invocation_evidence is not None:
            _record(
                invocation_evidence, command_name, full_argv, directory,
                log_output, result.returncode,
                "success" if result.returncode == 0 else "failure",
                "generation command completed" if result.returncode == 0 else f"{command_name} exited with code {result.returncode}",
                input_files,
            )

        if result.returncode == 0:
            # Look for generated Verilog files in multiple locations
            # SpinalHDL typically generates in current directory (.) or specified targetDirectory
            # Chisel might use generated/ or other directories
            search_locations = [
                directory,  # Root directory (SpinalHDL default)
                os.path.join(directory, "rtl"),  # Common target directory for SpinalHDL
                os.path.join(directory, "generated"),  # Common generated directory
                os.path.join(directory, "build"),  # Build directory
                os.path.join(directory, "verilog"),  # Verilog output directory
                os.path.join(directory, "target"),  # SBT target directory
            ]

            verilog_files = []
            for location in search_locations:
                if os.path.exists(location):
                    found_files = glob.glob(f"{location}/*.v")
                    # Filter by modification time (must be very recent, within last 2 minutes)
                    current_time = time.time()
                    recent_files = [
                        f
                        for f in found_files
                        if os.path.getmtime(f) > current_time - 120
                    ]
                    verilog_files.extend(recent_files)

            if verilog_files:
                # Preserve a reproducible producer order for multi-file RTL.
                verilog_files.sort(key=lambda f: os.path.relpath(f, directory))
                verilog_file = verilog_files[0]
                if invocation_evidence is not None and invocation_evidence:
                    invocation_evidence[-1]["generated_files"] = [
                        os.path.relpath(f, repo_root or directory).replace(os.sep, "/")
                        for f in verilog_files
                    ]
                print(f"[SUCCESS] Generated Verilog: {verilog_file}")
                return True, verilog_file, log_output

            print("[WARNING] SBT succeeded but no Verilog file found")
            print(f"[DEBUG] Searched locations: {search_locations}")
            return False, "", log_output
        else:
            print(f"[ERROR] {command_name} failed with return code {result.returncode}")
            return False, "", log_output

    except subprocess.TimeoutExpired as exc:
        if context is not None:
            context.stop_reason = "run_timeout" if run_budget_limited else "command_timeout"
        print(f"[ERROR] {command_name} execution timed out after {effective_timeout} seconds")
        if invocation_evidence is not None:
            def _text(value):
                return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else (value or "")

            partial_log = _text(exc.stdout) + _text(exc.stderr)
            _record(invocation_evidence, command_name, full_argv, directory,
                    partial_log, None, "timeout",
                    f"execution timed out after {effective_timeout} seconds", input_files)
        return False, "", "Timeout"
    except FileNotFoundError as e:
        print(f"[ERROR] {command_name} not found: {e}")
        if invocation_evidence is not None:
            _record(invocation_evidence, command_name, full_argv, directory,
                    "", None, "unavailable", str(e), input_files)
        return False, "", str(e)
    except Exception as e:
        print(f"[ERROR] {command_name} execution failed: {e}")
        if invocation_evidence is not None:
            _record(invocation_evidence, command_name, full_argv, directory,
                    "", None, "failure", str(e), input_files)
        return False, "", str(e)


def process_chisel_project(
    directory: str,
    repo_name: str = None,
    invocation_evidence: List[Dict[str, Any]] | None = None,
    context=None,
    execution_runner=None,
    reviewed_sbt_recipe=None,
    make_vars: dict[str, str] | None = None,
    pinned_tools: bool = False,
    available_build_tools: set[str] | None = None,
    top_module_override: str | None = None,
    generated_validator: Callable[[str, str, list[str]], bool | None] | None = None,
) -> Dict:
    """Process a Chisel/SpinalHDL project end-to-end.

    Args:
        directory (str): Root directory of the Chisel/SpinalHDL project
        repo_name (str): Repository name for heuristics
        invocation_evidence: Optional list to append one evidence dict per attempt.

    Returns:
        Dict: Configuration dictionary with project information
    """
    print(f"[INFO] Processing Chisel project: {directory}")

    # Step 1: Find Scala files
    scala_files = find_scala_files(directory)
    print(f"[INFO] Found {len(scala_files)} Scala files")

    if not scala_files:
        print("[ERROR] No Scala files found")
        return None

    # Step 2: Extract Chisel/SpinalHDL modules
    modules = extract_chisel_modules(scala_files)
    print(f"[INFO] Found {len(modules)} Chisel modules")

    if not modules:
        print("[ERROR] No Chisel modules found")
        return None

    # Step 3: Build dependency graph
    module_graph, module_graph_inverse = build_chisel_dependency_graph(modules)

    # Step 4: Identify top module
    top_module = find_top_module(module_graph, module_graph_inverse, modules, repo_name)

    if not top_module:
        print("[ERROR] Could not identify top module")
        return None

    if top_module_override is not None:
        if top_module_override in {name for name, _ in modules}:
            top_module = top_module_override

    print(f"[INFO] Top module: {top_module}")

    # Step 5: Configure build file (build.sbt or build.sc) - passing modules to find correct build file
    makefile = Path(directory) / "Makefile"
    if (any((Path(directory) / name).is_file() for name in ("build.mill", "build.sc"))
            and makefile.is_file()
            and not (available_build_tools is not None
                     and "sbt" in available_build_tools and "mill" not in available_build_tools
                     and (Path(directory) / "build.sbt").is_file())
            and re.search(r"(?m)^verilog\s*:", makefile.read_text(errors="replace"))):
        build_file, build_tool = str(makefile), "make"
    else:
        build_result = configure_build_file(
            directory, top_module, modules,
            available_build_tools=available_build_tools,
            allow_create=not pinned_tools,
        )
        if build_result is None:
            print("[ERROR] No source-owned build file for the selected Scala project")
            return None
        build_file, build_tool = build_result
    if make_vars:
        if build_tool != "make":
            raise ValueError("generator Make variables require an authored Make verilog target")
        make_text = makefile.read_text(encoding="utf-8", errors="replace")
        for name, value in make_vars.items():
            if (not isinstance(name, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]*", name)
                    or not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_./-]+", value)
                    or (not re.search(rf"(?m)^\s*{re.escape(name)}\s*(?:[?:+]?=)", make_text)
                        and f"$({name})" not in make_text)):
                raise ValueError("generator Make variable is not safely declared by source")
    if reviewed_sbt_recipe is not None:
        import hashlib
        sbt_file = Path(directory) / "build.sbt"
        properties = Path(directory) / "project" / "build.properties"
        expected = reviewed_sbt_recipe
        if (set(expected) != {"build_sbt_sha256", "build_properties_sha256", "main_class", "provenance"}
                or not sbt_file.is_file() or not properties.is_file()
                or hashlib.sha256(sbt_file.read_bytes()).hexdigest() != expected["build_sbt_sha256"]
                or hashlib.sha256(properties.read_bytes()).hexdigest() != expected["build_properties_sha256"]
                or properties.read_text().strip() != "sbt.version=1.6.0"):
            raise ValueError("reviewed SBT recipe does not match pinned project inputs")
        build_file, build_tool = str(sbt_file), "sbt"

    # Get the directory where build file is located - this is where we need to run the build tool
    build_directory = os.path.dirname(build_file)

    # Step 6: Detect HDL type (Chisel or SpinalHDL)
    hdl_type = detect_hdl_type(directory, build_file)
    print(f"[INFO] Detected HDL type: {hdl_type}")
    print(f"[INFO] Build directory: {build_directory}")
    print(f"[INFO] Build tool: {build_tool}")

    # Step 7: Try to find existing main Apps (get ALL candidates)
    app_candidates = ([(0, str(makefile), "verilog", "verilog", top_module)]
                      if build_tool == "make" else
                      find_all_main_apps(directory, top_module, hdl_type, repo_name))
    if pinned_tools and build_tool != "make":
        app_candidates = [candidate for candidate in app_candidates
                          if _app_belongs_to_build_project(candidate[1], build_file)]
    if (build_tool == "mill" and pinned_tools
            and re.search(r"\bobject\s+test\s+extends\s+\w*ModuleTests\b",
                          Path(build_file).read_text(encoding="utf-8", errors="replace"))):
        # Keep ordinary source generators first. Authored Mill test entry
        # points are a bounded fallback when the build explicitly exposes one.
        known = {candidate[1] for candidate in app_candidates}
        app_candidates += [candidate for candidate in find_all_main_apps(
            directory, top_module, hdl_type, repo_name, include_test_sources=True)
            if candidate[1] not in known and "/src/test/scala/" in candidate[1]
            and _app_belongs_to_build_project(candidate[1], build_file)]
    if reviewed_sbt_recipe is not None:
        app_candidates = [candidate for candidate in app_candidates
                          if candidate[2] == reviewed_sbt_recipe["main_class"]]
        if not app_candidates:
            raise ValueError("reviewed SBT main class was not discovered")

    success = False
    verilog_file = None
    log = ""
    final_main_class = None
    final_top_module = top_module
    selected_generated_files: list[str] = []
    rejected_generated_app = False

    if app_candidates and len(app_candidates) > 0:
        print(f"[INFO] Found {len(app_candidates)} App candidates, trying in order...")

        # Try each candidate in order of score
        for idx, (
            score,
            app_path,
            main_class,
            app_name,
            instantiated_module,
        ) in enumerate(app_candidates):
            print(
                f"[INFO] Trying App {idx+1}/{len(app_candidates)}: {app_name} (score: {score}, instantiates: {instantiated_module})"
            )

            # Try to run this App - use build_directory instead of directory
            success, verilog_file, log = emit_verilog(
                build_directory,
                app_path,
                main_class_override=main_class,
                build_tool=build_tool,
                invocation_evidence=invocation_evidence,
                repo_root=directory,
                context=context,
                execution_runner=execution_runner,
                make_vars=make_vars,
                mill_interactive=pinned_tools,
                selected_top=top_module if build_tool == "make" else None,
                pinned_tools=pinned_tools,
            )

            if success:
                generated_files = list(invocation_evidence[-1].get("generated_files", [])) if invocation_evidence else []
                if generated_validator is not None and len(app_candidates) > 1:
                    verdict = generated_validator(main_class, instantiated_module, generated_files)
                    if verdict is None:
                        return None
                    if verdict is False:
                        rejected_generated_app = True
                        success = False
                        print(f"[WARNING] App {app_name} generated RTL that failed validation; trying next App")
                        continue
                print(f"[SUCCESS] App {app_name} worked!")
                final_main_class = main_class
                final_top_module = instantiated_module
                selected_generated_files = generated_files
                break
            else:
                if context is not None and context.stop_reason in {"run_timeout", "command_timeout"}:
                    return None
                print(f"[WARNING] App {app_name} failed, trying next candidate...")
                # Show a snippet of the error
                if "ClassNotFoundException" in log:
                    print(f"[DEBUG] ClassNotFoundException - class may not be compiled")
                elif "error" in log.lower():
                    error_lines = [
                        line for line in log.split("\n") if "error" in line.lower()
                    ]
                    if error_lines:
                        print(f"[DEBUG] Error: {error_lines[0][:200]}")

        if not success:
            if rejected_generated_app:
                return None
            if reviewed_sbt_recipe is not None:
                return None
            print("[WARNING] All App candidates failed, will try generating new App")
    else:
        print(f"[INFO] No existing Apps found")

    # Step 8: If no existing App worked, generate a new one
    if not success:
        if context is not None and context.stop_reason in {"run_timeout", "command_timeout"}:
            return None
        print(f"[INFO] Generating new main App for {top_module}")
        if build_tool == "make":
            return None  # an authored Make target failed; do not invent a Scala app
        main_app = generate_main_app(directory, top_module, modules, hdl_type)
        success, verilog_file, log = emit_verilog(
            build_directory, main_app, build_tool=build_tool,
            invocation_evidence=invocation_evidence,
            repo_root=directory,
            context=context,
            execution_runner=execution_runner,
            mill_interactive=pinned_tools,
            selected_top=top_module if build_tool == "make" else None,
            pinned_tools=pinned_tools,
        )

        if not success:
            # Clean up the generated file since it didn't work
            try:
                if os.path.exists(main_app):
                    os.remove(main_app)
                    print(f"[INFO] Cleaned up failed generated App: {main_app}")
            except Exception:
                pass
        else:
            selected_generated_files = (list(invocation_evidence[-1].get("generated_files", []))
                                        if invocation_evidence else [])
            # Extract main class from generated app
            try:
                with open(main_app, "r", encoding="utf-8") as f:
                    content = f.read()

                match = re.search(r"object\s+(\w+)\s+extends\s+App", content)
                if match:
                    final_main_class = match.group(1)

                package_match = re.search(r"package\s+([\w.]+)", content)
                if package_match:
                    package_name = package_match.group(1)
                    final_main_class = f"{package_name}.{final_main_class}"
            except Exception:
                pass

    if not success:
        print("[ERROR] Failed to generate Verilog with all attempts")
        print(f"[LOG] {log}")
        return None
    if not success:
        print("[ERROR] Failed to generate Verilog with all attempts")
        print(f"[LOG] {log}")
        return None

    # Build configuration using the final successful values
    # Generate appropriate pre_script based on build tool
    pre_script = None
    if final_main_class:
        if build_tool == "make":
            pre_script = "make verilog" + "".join(f" {k}={v}" for k, v in (make_vars or {}).items())
        elif build_tool == "mill":
            # Detect mill module from build.sc
            mill_module = "design"
            build_sc = os.path.join(directory, "build.sc")
            if os.path.exists(build_sc):
                try:
                    with open(build_sc, "r", encoding="utf-8") as f:
                        content = f.read()
                    # Find all modules that extend appropriate base classes
                    module_matches = re.findall(
                        r"object\s+(\w+)\s+extends\s+(?:\w+(?:Module|NS))", content
                    )
                    if module_matches:
                        # Prefer the last module (usually the main one that depends on others)
                        # or look for 'generator', 'design', 'main' as common names
                        for preferred in ["generator", "design", "main"]:
                            if preferred in module_matches:
                                mill_module = preferred
                                break
                        else:
                            mill_module = module_matches[-1]  # Take the last one
                        print(f"[INFO] Detected Mill module: {mill_module}")
                except Exception:
                    pass
            pre_script = f"mill {mill_module}.runMain {final_main_class}"
        else:
            pre_script = f'sbt "runMain {final_main_class}"'

    config = {
        "name": repo_name or os.path.basename(directory),
        "folder": os.path.basename(directory),
        "files": (selected_generated_files if selected_generated_files else
                  ([os.path.relpath(verilog_file, directory)] if verilog_file else [])),
        "source_files": [os.path.relpath(path, directory) for name, path in modules],
        "top_module": final_top_module,
        "repository": "",
        "pre_script": pre_script,
        "is_simulable": success,
    }

    return config
