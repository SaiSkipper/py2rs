"""dataclass fields made with field(): every object gets its own container."""

from dataclasses import dataclass, field


@dataclass
class Order:
    name: str
    items: list[str] = field(default_factory=list)
    prices: dict[str, float] = field(default_factory=dict)
    tags: set[int] = field(default_factory=set)
    paid: bool = field(default=False)
    rate: float = 0.5

    def add(self, item: str, price: float) -> None:
        self.items.append(item)
        self.prices[item] = price
        self.tags.add(len(item))


a = Order("a")
b = Order("b")
a.add("pen", 1.25)
a.add("book", 12.0)
print(a.items, a.prices, len(a.tags), a.paid, a.rate)
print(b.items, b.prices, len(b.tags))
c = Order("c", ["x"], paid=True)
c.items.append("y")
print(c.items, c.paid, len(c.prices))
print(Order("d").items == b.items)
