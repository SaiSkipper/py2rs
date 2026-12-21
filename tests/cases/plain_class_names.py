# Classes named like Rust's own types and like py2rs's helpers.


class Vec:
    def __init__(self, x: int, y: int) -> None:
        self.x = x
        self.y = y

    def add(self, o: "Vec") -> "Vec":
        return Vec(self.x + o.x, self.y + o.y)


class String:
    def __init__(self, s: str) -> None:
        self.s = s


ps: list[Vec] = [Vec(1, 2), Vec(3, 4)]
t = ps[0].add(ps[1])
print(t.x, t.y, len(ps), String("a").s)


class Repr:
    def __init__(self, n: int) -> None:
        self.n = n

    def __repr__(self) -> str:
        return f"Repr({self.n})"


class Depth:
    def __init__(self, d: int) -> None:
        self.d = d


class Depth_:
    def __init__(self, e: int) -> None:
        self.e = e


def deep(n: int) -> int:
    if n == 0:
        return 0
    return 1 + deep(n - 1)


print([Repr(1), Repr(2)], Depth(3).d, Depth_(4).e, deep(5), ["a", "b'c"])
