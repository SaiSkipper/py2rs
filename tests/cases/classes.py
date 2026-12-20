# Classes are shared references; dataclasses get __init__, __repr__ and __eq__.
from dataclasses import dataclass


class Account:
    def __init__(self, owner: str, balance: float = 0.0):
        self.owner = owner
        self.balance = balance
        self.history: list[str] = []

    def deposit(self, amount: float) -> None:
        self.balance += amount
        self.history.append(f"+{amount}")

    def withdraw(self, amount: float) -> bool:
        if amount > self.balance:
            self.history.append(f"refused {amount}")
            return False
        self.balance -= amount
        self.history.append(f"-{amount}")
        return True

    def __repr__(self) -> str:
        return f"Account({self.owner!r}, {self.balance})"


@dataclass
class Item:
    name: str
    price: float
    qty: int = 1

    def total(self) -> float:
        return self.price * self.qty


@dataclass
class Vec2:
    x: int
    y: int

    def add(self, other: "Vec2") -> "Vec2":
        return Vec2(self.x + other.x, self.y + other.y)


class Counter:
    def __init__(self):
        self.n = 0

    def bump(self) -> int:
        self.n += 1
        return self.n

    def __str__(self) -> str:
        return f"Counter at {self.n}"

    def __eq__(self, other: "Counter") -> bool:
        return self.n == other.n


acc = Account("Sara", 100.0)
same = acc
same.deposit(50.5)
print(acc, acc.withdraw(500.0), acc.withdraw(20.0), acc.history, acc.balance)
print([acc], {"a": acc})

cart = [Item("pen", 1.5, 4), Item("book", 12.0), Item(price=3.25, name="tea", qty=2)]
print(cart)
print(sum(i.total() for i in cart), max(cart, key=lambda i: i.total()).name)
cart.sort(key=lambda i: i.price)
print([i.name for i in cart], Item("pen", 1.5, 4) == cart[0], Item("pen", 1.5) == cart[0], Item("pen", 1.5, 4) in cart)
v = Vec2(1, 2).add(Vec2(10, 20))
print(v, v == Vec2(11, 22), v != Vec2(0, 0))
v.x = 5
print(v)

c = Counter()
c.bump()
c.bump()
d = Counter()
print(c, str(d), c.bump(), c == d, d.bump() + d.bump() + d.bump(), c == d, [c] == [d])
counters = [Counter() for _ in range(3)]
for k in counters:
    for _ in range(counters.index(k) + 1):
        k.bump()
print([str(k) for k in counters])


class Node:
    def __init__(self, value: int):
        self.value = value
        self.children: list["Node"] = []

    def add(self, value: int) -> "Node":
        child = Node(value)
        self.children.append(child)
        return child

    def total(self) -> int:
        return self.value + sum(c.total() for c in self.children)

    def depth(self) -> int:
        if not self.children:
            return 1
        return 1 + max(c.depth() for c in self.children)


root = Node(1)
a = root.add(2)
a.add(4).add(8)
root.add(3)
print(root.total(), root.depth(), len(root.children), a.children[0].value)
