"""Count comparisons when a direct search finds the last item of a list."""

from pathlib import Path


def comparisons(items: list[int], target: int) -> int:
    for count, item in enumerate(items, start=1):
        if item == target:
            return count
    return len(items)


def draw_chart(results: list[tuple[int, int]]) -> str:
    bars = []
    for index, (size, count) in enumerate(results):
        x = 70 + index * 100
        width = 60
        height = count * 4
        y = 200 - height
        bars.append(f'  <rect x="{x}" y="{y}" width="{width}" height="{height}" fill="#2a55c4"/>')
        bars.append(f'  <text x="{x + 30}" y="{y - 6}">{count}</text>')
        bars.append(f'  <text x="{x + 30}" y="220">{size}</text>')
    return "\n".join(
        [
            '<svg xmlns="http://www.w3.org/2000/svg" '
            'width="400" height="250" viewBox="0 0 400 250">',
            '  <rect width="400" height="250" fill="white"/>',
            '  <g font-family="sans-serif" font-size="12" text-anchor="middle" fill="#222">',
            '  <text x="200" y="18" font-size="14">Comparisons by list size</text>',
            '  <path d="M50 30 V200 H365" stroke="#666" fill="none"/>',
            *bars,
            '  <text x="200" y="240">List size</text>',
            '  <text transform="translate(20 115) rotate(-90)">Comparisons</text>',
            "  </g>",
            "</svg>",
            "",
        ]
    )


if __name__ == "__main__":
    results = [(size, comparisons(list(range(size)), size - 1)) for size in (10, 20, 40)]
    for size, count in results:
        print(f"{size} items: {count} comparisons")
    asset = Path(__file__).resolve().parents[1] / "assets" / "comparisons.svg"
    asset.parent.mkdir(exist_ok=True)
    asset.write_text(draw_chart(results), encoding="utf-8")
