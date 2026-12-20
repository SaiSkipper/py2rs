def bad(target: list[int], x: int) -> int:
    target.append(x)
    return x


xs = [3, 1, 2]
xs.sort(key=lambda x: len(xs) * 100 + x)
print(xs)
ys = [2, 1]
ys.sort(key=lambda y: bad(ys, y))
