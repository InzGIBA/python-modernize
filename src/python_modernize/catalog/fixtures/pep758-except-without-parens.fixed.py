try:
    value = int(raw)
except ValueError, TypeError:
    value = 0
except (KeyError, IndexError) as exc:
    value = exc
except ValueError:
    value = -1
