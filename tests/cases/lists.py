# Lists are shared references in Python; the translation keeps that.
a = [1, 2, 3]
b = a
b.append(4)
print(a, b, a == b, len(a))
c = a.copy()
c.append(5)
print(a, c, a[:] == a, a[:] == c)
grid = [[0] * 3] * 2
grid[0][1] = 7
print(grid)
grid2 = [[0] * 3 for _ in range(2)]
grid2[0][1] = 7
print(grid2)
nums = [5, 3, 8, 1, 9, 2]
nums.sort()
print(nums, nums[::-1], nums[1:4], nums[-2:], nums[::2], nums[5:1:-2])
nums.sort(reverse=True)
print(nums)
nums.insert(0, 100)
nums.insert(-1, 50)
nums.insert(99, 7)
print(nums, nums.pop(), nums.pop(0), nums.pop(-2), nums)
nums.remove(8)
print(nums, nums.index(9), nums.count(1), 3 in nums, 42 in nums)
nums.extend([4, 4])
nums += [6]
nums += nums
print(nums, len(nums))
del nums[0]
del nums[-1]
nums.reverse()
print(nums)
words = ["pear", "Fig", "apple", "fig", "Banana", "kiwi"]
print(sorted(words), sorted(words, key=len), sorted(words, key=lambda w: w.lower()), sorted(words, key=len, reverse=True))
pairs = [(2, "b"), (1, "z"), (2, "a"), (1, "a")]
pairs.sort()
print(pairs, max(pairs), min(pairs))
print([1, 2] < [1, 3], [1, 2] < [1, 2, 0], [2] > [1, 9], [[1, 2], [3]] == [[1, 2], [3]], [] < [0])
print([x * y for x in range(1, 4) for y in range(x) if (x + y) % 2 == 1])
matrix = [[1, 2, 3], [4, 5, 6]]
print([[row[i] for row in matrix] for i in range(3)])
growing = [1]
for x in growing:
    if x < 20:
        growing.append(x * 2)
print(growing)
shrinking = [1, 2, 3, 4, 5, 6]
for x in shrinking:
    shrinking.remove(x)
print(shrinking)
stack: list[int] = []
for i in range(5):
    stack.append(i * i)
while stack:
    print(stack.pop(), end=" ")
print()
print([1, 2] + [3], [0] * 4, 2 * [7], list("abc"), list(range(3)))
print([len(w) for w in words], any(w == "kiwi" for w in words), all(len(w) > 2 for w in words))
nested = [[3, 1], [2], []]
for inner in nested:
    inner.sort()
print(nested, sorted(nested), [n for inner in nested for n in inner])
print(list(reversed([1, 2, 3])), list(enumerate(["a", "b"], 1)), list(zip([1, 2, 3], "ab")))
