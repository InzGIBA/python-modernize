#//@ python: 3.14
try:
    value = int(raw)
except (ValueError, TypeError):  #~ pep758-except-without-parens
    value = 0
except (KeyError, IndexError) as exc:
    value = exc
except ValueError:
    value = -1
