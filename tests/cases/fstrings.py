# f-strings and the format spec mini-language.
pi = 3.14159265358979
n = 1234567
name = "Rust"
print(f"{pi:.2f}|{pi:10.3f}|{pi:<10.1f}|{pi:^10.4f}|{pi:+.2f}|{-pi:.0f}|{pi:%}|{0.256:.1%}")
print(f"{n:,}|{n:_}|{n:>12,}|{n:012,}|{-n:012,}|{n:x}|{n:X}|{n:o}|{n:b}|{255:08b}|{n:_x}")
print(f"{n:d}|{n:10d}|{n:<10d}|{n:^10d}|{n:+d}|{-n: d}|{n: d}|{n:=+12d}|{n:*>12}|{n:.2f}|{7:%}")
print(f"[{name}]|[{name:10}]|[{name:>10}]|[{name:^10}]|[{name:*^11}]|[{name:.2}]|[{name:>8.3}]|[{'عربي':-<8}]")
print(f"{2.5:.0f}|{3.5:.0f}|{0.125:.2f}|{0.375:.2f}|{1e22:.1f}|{1.5e-10:.12f}|{-0.0:.1f}|{-0.001:.2f}")
print(f"{float('inf'):.2f}|{float('-inf'):8.1f}|{float('nan'):F}|{float('inf'):010f}|{1e300:,.0f}")
print(f"{1234.5:,}|{1234.5:,.2f}|{0.5:}|{1e20:,}|{12.0:010}|{-3.25:>8}|{1.0:<6}|{123456789.0:_.1f}")
print(f"{n!r} {name!r} {[1, 2]!r} {['a']!r} {name!s} {pi!r} {(1, 2.0)}")
items = [("apple", 3, 0.5), ("banana", 12, 0.25), ("cherry", 100, 2.0)]
print(f"{'item':<10}{'qty':>5}{'price':>8}")
for item, qty, price in items:
    print(f"{item:<10}{qty:>5}{price:>8.2f}")
total = sum(q * p for _, q, p in items)
print(f"{'total':<10}{'':>5}{total:>8.2f}")
print(f"{{literal}} {n // 1000}k {name.upper()} {len(name) * 2} {'yes' if n > 5 else 'no'}")
