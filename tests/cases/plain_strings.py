# Building and taking apart strings.
def caesar(text: str, shift: int) -> str:
    out = ""
    for ch in text:
        if "a" <= ch <= "z":
            out += chr((ord(ch) - ord("a") + shift) % 26 + ord("a"))
        else:
            out += ch
    return out


def is_palindrome(s: str) -> bool:
    letters = [c.lower() for c in s if c not in " ,:"]
    return letters == letters[::-1]


secret = caesar("hello, world", 3)
print(secret, caesar(secret, -3))
for s in ["Never odd or even", "py2rs", "A man, a plan, a canal: Panama"]:
    print(repr(s), is_palindrome(s))
line = "name=Lina; age=31; city=Amman"
fields: dict[str, str] = {}
for part in line.split("; "):
    kv = part.split("=")
    fields[kv[0]] = kv[1]
print(sorted(fields.items()))
print(int(fields["age"]) + 1, fields["city"].lower(), len(line), line.count("a"))
words = line.replace(";", "").split()
print(" | ".join(w.upper() for w in words), words[0].startswith("name"))
