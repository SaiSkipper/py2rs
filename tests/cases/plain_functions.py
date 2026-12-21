# Functions that read, change and return lists; recursion; while loops.
def bubble(xs: list[int]) -> int:
    swaps = 0
    n = len(xs)
    changed = True
    while changed:
        changed = False
        for i in range(n - 1):
            if xs[i] > xs[i + 1]:
                xs[i], xs[i + 1] = xs[i + 1], xs[i]
                swaps += 1
                changed = True
    return swaps


def mean(xs: list[float]) -> float:
    return sum(xs) / len(xs)


def fib(n: int) -> int:
    if n < 2:
        return n
    return fib(n - 1) + fib(n - 2)


def collatz(n: int) -> list[int]:
    steps = [n]
    while n != 1:
        if n % 2 == 0:
            n = n // 2
        else:
            n = 3 * n + 1
        steps.append(n)
    return steps


def histogram(words: list[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for w in words:
        counts[w] = counts.get(w, 0) + 1
    return counts


data = [5, 3, 9, -2, 7, 3, 0]
print(bubble(data), data)
print(mean([1.5, 2.25, 4.0]), mean([0.1] * 10))
print([fib(k) for k in range(15)])
path = collatz(27)
print(len(path), max(path), path[:8], path[-1])
h = histogram("to be or not to be that is the question".split())
for word, n in sorted(h.items()):
    print(word, n)
total = 0
k = 0
while total < 1000:
    k += 1
    total += k * k
print(k, total, total // 7, total % 7, -total // 7, -total % 7)
