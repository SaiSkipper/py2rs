# Conway's game of life on a small grid: nested lists, nested loops, continue.


def neighbours(g: list[list[int]], r: int, c: int) -> int:
    n = 0
    for dr in [-1, 0, 1]:
        for dc in [-1, 0, 1]:
            if dr == 0 and dc == 0:
                continue
            rr = r + dr
            cc = c + dc
            if 0 <= rr < len(g) and 0 <= cc < len(g[0]):
                n += g[rr][cc]
    return n


def step(g: list[list[int]]) -> list[list[int]]:
    out = [[0] * len(g[0]) for _ in range(len(g))]
    for r in range(len(g)):
        for c in range(len(g[0])):
            k = neighbours(g, r, c)
            if g[r][c] == 1 and k in (2, 3):
                out[r][c] = 1
            elif g[r][c] == 0 and k == 3:
                out[r][c] = 1
    return out


g = [[0, 1, 0, 0], [0, 1, 0, 0], [0, 1, 0, 0], [0, 0, 0, 0]]
for _ in range(3):
    g = step(g)
    print(["".join("#" if x else "." for x in row) for row in g])
