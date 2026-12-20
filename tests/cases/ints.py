# Integer semantics where Python and Rust differ: floor division, modulo,
# shifts, true division, exact int/float comparison.

def show(a: int, b: int) -> None:
    print(a, b, a // b, a % b, divmod(a, b), a / b)


for a in [7, -7, 0, 1, -1, 9223372036854775807, -9223372036854775807]:
    for b in [2, -2, 3, -3, 1, -1, 7]:
        show(a, b)

print(2 ** 10, (-2) ** 63, 3 ** 0, 0 ** 0, 2 ** -1, 10 ** -3)
print(1 << 62, -1 << 3, 5 >> 1, -5 >> 1, -1 >> 100, 5 >> 64)
print(6 & 3, 6 | 3, 6 ^ 3, ~5, ~-1, -6 & 0xFF)
print(abs(-5), abs(0), max(3, 9, 2), min(4, -4), max([1, 5, 3]), min(x * x for x in range(-3, 4)))
print(round(25, -1), round(35, -1), round(-25, -1), round(1234, -2), round(7, 2))
print(int("42"), int("  -17  "), int("1_000_000"), int("+8"), int("٤٢"), int(3.99), int(-3.99), int(True))
print(9007199254740993 == 9007199254740992.0, 9007199254740993 > 9007199254740992.0)
print(9007199254740993 / 1, 9223372036854775807 / 3, -9223372036854775807 / 7)
print(1 < 1.5, 2 <= 2.0, 3 == 3.0, -1 > -1.5, 10 != 10.0)
print(sum([1, 2, 3]), sum(range(101)), sum([x for x in range(10) if x % 3 == 0]))
total = 0
for i in range(1, 30):
    total += i * i * i
print(total, total // 7, total % 7)
n = 1
for i in range(1, 21):
    n *= i
print(n, n // 1000003, n % 1000003)
print(len(range(0, 10, 3)), len(range(10, 0, -3)), 5 in range(0, 10, 5), 6 in range(0, 10, 5))
print(list(range(10, 0, -3)), list(range(-5, 5, 4)), list(range(3, 3)))
print(-7 // 2 * 3 % 5, (2 + 3) * -4 // 3)
