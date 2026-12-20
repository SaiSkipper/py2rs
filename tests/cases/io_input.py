name = input("Your name: ")
n = int(input())
total = 0
for i in range(n):
    line = input()
    parts = line.split()
    total += int(parts[1])
    print(f"{parts[0]:>8}: {int(parts[1]):5d}")
print(f"Hello {name}, total {total}")
print(input())
