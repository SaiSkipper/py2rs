"""Python calls the key even when there is only one item to sort."""


def inverse(xs: list[int]) -> list[int]:
    return sorted(xs, key=lambda w: 10 // w)


print(inverse([5, 2, 1]))
print(inverse([0]))
