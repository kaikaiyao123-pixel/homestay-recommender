"""导出图表交付物自检：SVG 自包含、PNG 已正确渲染。

这些图是作品集的交付物，必须保证离线可打开且内容完整，
因此把导出时的校验固化为测试，避免后续改动破坏资源。
"""

import re
import struct
import xml.etree.ElementTree as ET
from pathlib import Path

DIAGRAMS = Path(__file__).parent.parent / "docs" / "diagrams"

SVG_SPECS = {
    "architecture-deploy.svg": (680, 520),
    "architecture-backend.svg": (680, 470),
    "er-diagram.svg": (680, 700),
}
PNG_SPECS = {
    "architecture-deploy.png": (1360, 1040),
    "architecture-backend.png": (1360, 940),
    "er-diagram.png": (1360, 1400),
}


def test_diagram_svgs_are_self_contained_and_valid():
    numeric = ("x", "y", "x1", "y1", "x2", "y2", "cx", "cy", "r")
    for name, (width, height) in SVG_SPECS.items():
        path = DIAGRAMS / name
        assert path.exists(), "缺少导出图: %s" % name
        text = path.read_text(encoding="utf-8")

        # XML 良构即校验了标签配对；viewBox 决定导出画布尺寸
        root = ET.fromstring(text)
        viewbox = [float(v) for v in root.get("viewBox", "").split()]
        assert viewbox == [0.0, 0.0, float(width), float(height)], \
            "%s viewBox 与导出规格不符" % name

        # 离线可用：不得引用任何外部资源
        assert not re.findall(r'(?:src|href)\s*=\s*["\']https?://', text), \
            "%s 引入外部资源，破坏离线可用" % name

        # 坐标必须是有限数且不越出画布（path 的 d 为自由格式，单独跳过）
        for element in root.iter():
            for attr in numeric:
                value = element.get(attr)
                if value is None:
                    continue
                number = float(value)
                assert number == number and abs(number) != float("inf"), \
                    "%s 存在非法坐标 %s=%s" % (name, attr, value)
                assert -1 <= number <= max(width, height) + 1, \
                    "%s 坐标越界 %s=%s" % (name, attr, value)

        text_count = sum(1 for e in root.iter() if e.tag.split("}")[-1] == "text")
        assert text_count >= 10, "%s 内容疑似缺失（仅 %d 个文本）" % (name, text_count)


def test_diagram_pngs_are_rendered():
    for name, (width, height) in PNG_SPECS.items():
        path = DIAGRAMS / name
        assert path.exists(), "缺少 PNG 导出: %s" % name
        header = path.read_bytes()[:24]
        assert header[:8] == b"\x89PNG\r\n\x1a\n", "%s 不是有效 PNG" % name
        assert struct.unpack(">II", header[16:24]) == (width, height), \
            "%s PNG 尺寸不符" % name
        # 纯白画布的 PNG 仅数 KB；>50KB 说明确实渲染了文字与色块
        assert path.stat().st_size > 50 * 1024, "%s 疑似空白图" % name
