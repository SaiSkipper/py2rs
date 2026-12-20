# The places where a naive translation to Rust gives a different answer.

# Floor division and modulo round towards minus infinity in Python.
print(-7 // 2, -7 % 2, 7 % -3)
print(-7.5 // 2, -7.5 % 2)

# round() uses banker's rounding, and floats print in their shortest form.
print(round(2.5), round(3.5), round(-0.5))
print(0.1 + 0.2, 1e16, 1 / 3)
print(f"{2.675:.2f} {1234567.891:,.1f} {-17:05d} {42:>6}|")

# Strings are indexed by character, not by byte.
word = "naïve café"
print(len(word), word[2], word[-4:], word.upper())

# Lists are shared, not copied, when assigned.
a: list[int] = [3, 1, 2]
b = a
b.append(0)
a.sort()
print(a, b)
