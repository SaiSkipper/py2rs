# Strings are sequences of code points in Python, UTF-8 bytes in Rust.
s = "Hello, عالم! 🌍"
print(len(s), s[0], s[7], s[-1], s[-2], s[2:9], s[::2], s[::-1], s[-3:], s[100:], s[:-100])
print(s.upper(), s.lower(), "ΣΑΣ ΟΔΟΣ".lower(), "straße".upper(), "İstanbul".lower(), "ǅ".upper(), "ﬁ".upper())
print("  a b  c ".split(), " a,b,,c ".split(","), "a b c d".split(" ", 2), "x".split(","), "".split(), "\u2003a\u00a0b\x1cc".split())
print("  padded\t\n".strip(), "xxhixx".strip("x"), "  left".lstrip(), "right  ".rstrip(), "\u3000wide\u3000".strip())
print("-".join(["a", "b", "c"]), "".join([]), ", ".join(w.upper() for w in ["x", "y"]))
print("banana".replace("a", "o"), "banana".replace("a", "o", 2), "abc".replace("", "-"), "aaa".replace("a", "aa"))
print("banana".find("na"), "banana".find("x"), "عالم عالم".find("لم"), "banana".rfind("na"), "banana".count("a"), "banana".count(""), "banana".index("n"))
print("abc".startswith("ab"), "abc".endswith("bc"), "abc".startswith(""), "b" in "abc", "x" not in "abc", "" in "abc")
print("123".isdigit(), "١٢٣".isdigit(), "²".isdigit(), "12a".isdigit(), "".isdigit(), "abcء".isalpha(), "a1".isalnum(), " \t".isspace())
print("ABC".isupper(), "AbC".isupper(), "abc".islower(), "123".islower(), "ΣΑΣ".isupper(), "٣".isdecimal(), "½".isnumeric())
print("42".zfill(5), "-42".zfill(5), "+7".zfill(4), "abc".zfill(2), "ab".center(7, "*"), "ab".center(6), "x".ljust(3, "."), "x".rjust(3))
print(repr("it's"), repr('say "hi"'), repr("both ' and \""), repr("tab\tnew\nline\\"), repr("\x00\x1f\x7f\x80\xa0é"), repr("عربي"), repr("\u200b\U0001F600"))
print(ord("a"), ord("ع"), ord("🌍"), chr(65), chr(1593), chr(128512), chr(0x2028) == "\u2028")
print("ab" * 3, 3 * "-" if False else "-" * 3, "x" * 0, "x" * -2, "abc" < "abd", "Z" < "a", "é" > "z", "ab" < "abc")
word = ""
for ch in "سلام":
    word = ch + word
print(word, len(word), word == "مالس")
letters: list[str] = []
for i in range(len(s)):
    if s[i].isalpha():
        letters.append(s[i])
print(letters, "".join(sorted(letters)))
t = "The Quick Brown Fox"
print(t.lower().split(), [w[0] for w in t.split()], t[4:9].upper(), t.replace(" ", "_").lower())
print(str(12) + str(3.5) + str(True) + str([1, 2]) + str((1, "a")), str("x"))
