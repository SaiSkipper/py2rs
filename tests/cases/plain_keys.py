"""key= functions: names, signs, ties and types that need care in Rust."""


def near(xs: list[float], b: float) -> list[float]:
    return sorted(xs, key=lambda w: abs(w - b))


def scaled(xs: list[float], a: float) -> list[float]:
    return sorted(xs, key=lambda w: w * a, reverse=True)


def nearest(xs: list[int], a: int, b: int) -> int:
    return min(xs, key=lambda x: abs(x - a) + abs(x - b))


floats = [1.5, -2.0, 0.5]
floats.sort(key=lambda w: -w)
print(floats, near([1.0, 9.0, 4.0], 5.0), scaled([1.0, 9.0, 4.0], -1.0))
print(nearest([1, 20, 8, 7], 9, 6), max(floats, key=lambda f: f * f), min(floats, key=lambda f: -f))

nums = [12, 7, 1, 9, 4]
nums.sort(key=lambda w: w % 4)
print(nums)
nums.sort(key=lambda w: (w > 5, -w))
print(nums)
print(sorted(nums, key=lambda w: w // 3, reverse=True), max(nums, key=lambda w: w % 5))

words = ["pear", "Fig", "apple", "kiwi", "FIG"]
words.sort(key=lambda w: w.lower())
print(words)
print(sorted(words, key=lambda w: (len(w), w)), sorted(words, key=lambda w: w[:1], reverse=True))
print(max(words, key=lambda w: len(w)), min(words, key=lambda w: (len(w), w.lower())))

pairs = [("a", 2), ("b", 9), ("c", 9), ("d", 1)]
print(max(pairs, key=lambda p: p[1]), min(pairs, key=lambda p: p[1]))
pairs.sort(key=lambda p: -p[1])
print(pairs)
points = [(1, 5), (4, 2), (3, 3)]
print(min(points, key=lambda p: p[1]), max(points, key=lambda p: p[0] * p[1]))
