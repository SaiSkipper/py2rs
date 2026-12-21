# Classes with methods that change their fields, and lists of them.
from dataclasses import dataclass


@dataclass
class Item:
    name: str
    price: float
    qty: int


class Cart:
    def __init__(self, owner: str) -> None:
        self.owner = owner
        self.items: list[Item] = []
        self.discount = 0.0

    def add(self, name: str, price: float, qty: int) -> None:
        self.items.append(Item(name, price, qty))

    def count(self) -> int:
        return sum(it.qty for it in self.items)

    def total(self) -> float:
        t = 0.0
        for it in self.items:
            t += it.price * it.qty
        return t * (1 - self.discount)

    def cheapest(self) -> str:
        best = 0
        for i in range(len(self.items)):
            if self.items[i].price < self.items[best].price:
                best = i
        return self.items[best].name


cart = Cart("Mona")
cart.add("tea", 3.5, 2)
cart.add("bread", 1.25, 1)
cart.add("cheese", 7.8, 3)
cart.discount = 0.1
print(cart.owner, cart.count(), round(cart.total(), 2), cart.cheapest())
print(f"{cart.total():.3f} {cart.total():10.2f}|")
print(cart.items[1])
names = [it.name.upper() for it in cart.items if it.qty > 1]
print(names, ", ".join(names), len(names))
