# Objects in a list, changed in place through a method.


class Item:
    def __init__(self, name: str, price: float, qty: int) -> None:
        self.name = name
        self.price = price
        self.qty = qty

    def value(self) -> float:
        return self.price * self.qty


class Store:
    def __init__(self) -> None:
        self.items: list[Item] = []

    def add(self, name: str, price: float, qty: int) -> None:
        self.items.append(Item(name, price, qty))

    def total(self) -> float:
        t = 0.0
        for it in self.items:
            t += it.value()
        return t

    def cheapest(self) -> str:
        best = self.items[0].name
        low = self.items[0].price
        for it in self.items:
            if it.price < low:
                low = it.price
                best = it.name
        return best

    def restock(self, n: int) -> None:
        for it in self.items:
            if it.qty < n:
                it.qty = n


s = Store()
s.add("pen", 1.25, 10)
s.add("book", 12.5, 2)
s.add("cup", 4.0, 0)
print(s.total(), s.cheapest())
s.restock(3)
print([it.qty for it in s.items], s.total())
