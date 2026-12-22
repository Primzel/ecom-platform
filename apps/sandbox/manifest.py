"""The scenario manifest: what the seeder created and what each item is for."""
from dataclasses import dataclass, field

OK = 'ok'
NEEDS_KEYS = 'needs keys'


@dataclass
class Entry:
    area: str
    key: str
    purpose: str
    status: str = OK


@dataclass
class Manifest:
    entries: list = field(default_factory=list)

    def add(self, area, key, purpose, status=OK):
        self.entries.append(Entry(area, key, purpose, status))

    def render(self):
        """A plain-text table. It holds keys, codes and titles only, never credential values."""
        if not self.entries:
            return 'Nothing seeded.'
        headers = ('Area', 'Key', 'Status', 'Exercises')
        rows = [(e.area, e.key, e.status, e.purpose) for e in self.entries]
        widths = [max(len(str(row[i])) for row in rows + [headers]) for i in range(3)]
        line = '  '.join('{:<%d}' % w for w in widths) + '  {}'
        out = [line.format(*headers), line.format(*('-' * w for w in widths), '-' * 9)]
        out += [line.format(*row) for row in rows]
        return '\n'.join(out)
