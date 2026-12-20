from dataclasses import dataclass


def fib(n: int) -> int:
    if n < 2:
        return n
    return fib(n - 1) + fib(n - 2)


@dataclass
class Point:
    x: float
    y: float

    def dist2(self) -> float:
        return self.x * self.x + self.y * self.y


def main() -> None:
    print([fib(i) for i in range(10)])
    print(-7 // 2, -7 % 2, 7 // -2, 7 % -2)
    print(1.0, 0.1 + 0.2, 1e16, 1e-5, 1 / 3, 10 / 2)
    words = "the quick brown fox jumps over the lazy dog".split()
    counts: dict[str, int] = {}
    for w in words:
        counts[w] = counts.get(w, 0) + 1
    print(counts)
    p = Point(3.0, 4.0)
    print(p, p.dist2())
    s = "سلام عليكم"
    print(len(s), s[0], s[-1], s[::-1])
    total = 0.0
    for i in range(1, 11):
        total += i / 10
    print(f"total={total:.2f} {total!r}")
    names = sorted(counts, key=lambda k: (-counts[k], k))
    print(names[:3])


if __name__ == "__main__":
    main()
