"""TripFlow CLI 入口"""

import asyncio
from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from src.orchestrator import Orchestrator

console = Console()


def print_itinerary(result):
    """格式化输出行程"""
    console.print("\n🧳 [bold blue]TripFlow - 旅行规划助手[/bold blue]")
    console.print("═" * 50)

    it = result.itinerary
    if not it:
        console.print("[red]❌ 生成行程失败[/red]")
        if result.errors:
            for err in result.errors:
                console.print(f"  [red]• {err}[/red]")
        return

    if result.errors:
        console.print(f"\n[yellow]⚠️ 部分结果（{len(result.errors)} 个警告）[/yellow]")
        for err in result.errors:
            console.print(f"  [yellow]• {err}[/yellow]")

    console.print(f"\n📋 [bold]{it.title}[/bold]")
    console.print(f"💰 总花费预估: [green]¥{it.total_cost_estimate:.0f}[/green]")
    if it.status == "partial":
        console.print("[yellow]状态：部分结果（部分数据不可用）[/yellow]")
    elif it.status == "error":
        console.print("[red]状态：生成失败[/red]")
        return

    for day in it.days:
        console.print(f"\n[bold cyan]📅 第{day.day_index}天：{day.theme}[/bold cyan] [dim](预估: ¥{day.cost_estimate:.0f})[/dim]")
        for item in day.items:
            time_str = f" {item.time}" if item.time else ""
            cost_str = f"¥{item.cost:.0f}" if item.cost > 0 else "免费"
            icon = {"poi": "🏯", "meal": "🍜", "transport": "🚗", "stay": "🏨"}.get(item.type, "•")
            console.print(f"  {icon}{time_str} {item.name} ({cost_str})")
            if item.source:
                console.print(f"    [dim]来源: {item.source}[/dim]")

    console.print("\n" + "═" * 50)


async def main():
    import sys
    if len(sys.argv) < 2:
        console.print("[yellow]用法: python -m src.cli \"你的旅行需求\"[/yellow]")
        console.print("[dim]示例: python -m src.cli \"东京玩一周预算5000喜欢美食\"[/dim]")
        sys.exit(1)

    query = " ".join(sys.argv[1:])
    console.print(f"\n🔍 [bold]正在为您规划:[/bold] {query}\n")

    orch = Orchestrator()

    with console.status("[bold green]正在处理..."):
        console.print("📝 解析意图...")
        console.print("🔍 搜索比价...")
        console.print("📚 检索攻略...")
        console.print("📋 生成行程...")
        result = await orch.run(query)

    print_itinerary(result)


if __name__ == "__main__":
    asyncio.run(main())