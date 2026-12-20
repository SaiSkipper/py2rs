def parse_age(text: str) -> int:
    n = int(text)
    if n < 0:
        raise ValueError(f"age cannot be negative: {n}")
    return n


print(parse_age("40"))
print(parse_age("-2"))
