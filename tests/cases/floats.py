# Float printing and arithmetic exactly as CPython does it.
import math

values = [0.0, -0.0, 1.0, -1.5, 0.1, 0.2, 0.1 + 0.2, 1 / 3, 2 / 3, 1e16, 1e15, 123456789012345678.0,
          1e-4, 1e-5, 0.00012345, 1.5e300, 5e-324, 2.5, 3.5, 1e22, 1e23, 100.0, 12345.678]
for v in values:
    print(v, repr(v), str(v), -v)

print(7.5 // 2, -7.5 // 2, 7.5 % 2, -7.5 % 2, 7.5 % -2, divmod(-7.5, 2), divmod(7.0, -2.0))
print(5.0 % 0.1, 1e300 * 1e10, -1e300 * 1e10, 0.1 * 3)
print(2.0 ** 0.5, 2 ** 0.5, 4.0 ** -1, (-2.0) ** 3, (-8.0) ** 2.0, 1.0 ** 1e300, 0.0 ** 0)
print(round(2.5), round(3.5), round(-2.5), round(0.5), round(1.5), round(2.675, 2), round(-0.4), round(1234.5678, -2))
print(round(0.125, 2), round(0.375, 2), round(5.5e-7, 6), round(1e300, 2), round(-0.0001, 2))
print(int(1e18), int(-2.9), math.floor(-2.5), math.ceil(-2.5), math.floor(2.0), math.sqrt(2.0), math.sqrt(16))
print(math.pi, math.e, math.inf, -math.inf, math.isqrt(99), math.fabs(-3), math.isnan(1.0))
print(float("1.5"), float(" -2e3 "), float("inf"), float("-Infinity"), float("nan"), float("1_0.5"), float(".5"), float("5."))
print(sum([0.1] * 10), sum([1e100, 1.0, -1e100]), sum([0.1, 0.2, 0.3]), sum([-0.0]))
xs = [3.5, -1.0, 2.25, 9.0, -7.125]
print(max(xs), min(xs), sorted(xs), sorted(xs, reverse=True))
print(1.0 < 2, 0.1 + 0.2 == 0.3, 0.5 == 0.5, float("nan") == float("nan"), float("nan") != 1.0)
big = 1.0
for i in range(30):
    big = big * 10.0 + 0.3
print(big, big / 7, big // 7)
print(max(float("nan"), 1.0), max(1.0, float("nan")), min(float("nan"), 2.0))
print(abs(-0.0), -0.0 == 0.0, 1 / 1e-320, 10 / 4, 9 / 3, -9 / 3)
print(3 * 1.1, 1.1 * 3, 100 * 1.1, 0.1 + 0.7, 4.35 * 100, 1.15 * 3)
