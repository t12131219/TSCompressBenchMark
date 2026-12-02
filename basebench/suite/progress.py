from __future__ import annotations

from collections import Counter, defaultdict
import os
import sys


class Progress:
    def __init__(self, registry, cases, mode, detail, stream=None):
        self.stream = sys.stderr if stream is None else stream
        self.mode = ('live' if self.stream.isatty() else 'log') if mode == 'auto' else mode
        self.detail = detail
        self.names = {str(row['id']): row['algorithm'] for row in registry}
        self.groups = defaultdict(list)
        self.states = {}
        self.statuses = {}
        self.steps = defaultdict(list)
        for case, selection in cases:
            self.groups[selection if selection in self.names else None].append(case)
            self.states[case] = 'pending'
        self.order = sorted(self.groups, key=lambda key: (key is None, int(key) if key else 0))
        self.total = len(self.order) - (None in self.groups)
        self.cursor = 0
        self.previous_lines = 0
        self.viewport = None
        if self.mode == 'live':
            try:
                size = os.get_terminal_size(self.stream.fileno())
            except OSError:
                pass
            else:
                if size.lines >= 4 and size.columns:
                    self.viewport = size

    def _counts(self, key):
        return Counter(self.statuses.get(case) for case in self.groups[key])

    def _summary(self):
        counts = [self._counts(key) for key in self.order if key is not None]
        ended = sum(not count[None] for count in counts)
        successful = sum(not (count[None] or count['failed'] or count['skipped'] or count['incompatible']) and count['passed'] > 0
                         for count in counts)
        return f'Algorithms ended {ended}/{self.total}; required cases passed {successful}/{self.total}'

    def _lines(self, key):
        cases = self.groups[key]
        count = self._counts(key)
        if key is None:
            title = '[unassigned]'
        else:
            title = f'[{self.order.index(key)+1}/{self.total}] #{key} {self.names.get(key, key)}'
        stages = ', '.join(dict.fromkeys(self.states[case] for case in cases if case not in self.statuses)) or 'finished'
        yield (f'{title}: {stages}; cases {len(cases)-count[None]}/{len(cases)}; '
               f'passed={count["passed"]} expected-rejection={count["rejected_as_expected"]} '
               f'failed={count["failed"]} environment-limited={count["skipped"]}'
               + (f' incompatible={count["incompatible"]}' if count["incompatible"] else ''))
        if self.detail == 'case':
            for case in cases:
                state = self.statuses.get(case, self.states[case])
                if self.mode == 'log':
                    state = ' → '.join((*self.steps[case], state))
                yield f'  {case}: {state}'

    def _write(self, lines):
        print('\n'.join(lines), file=self.stream, flush=True)

    def start(self):
        if self.mode == 'live':
            self._refresh()
        elif self.mode == 'log':
            self._write([self._summary()])

    def set(self, case, stage, status=None):
        if self.mode == 'off':
            return
        self.states[case] = stage
        if status is not None:
            self.statuses[case] = status
        elif self.mode == 'log' and self.detail == 'case':
            self.steps[case].append(stage)
        if self.mode == 'live':
            self._refresh()
        elif status is not None:
            while self.cursor < len(self.order):
                key = self.order[self.cursor]
                if self._counts(key)[None]:
                    break
                self._write(self._lines(key))
                self.cursor += 1

    def _refresh(self, footer=None):
        lines = [self._summary(), *(line for key in self.order for line in self._lines(key))]
        if footer:
            lines.append(footer)
        elif self.viewport is not None:
            limit = self.viewport.lines - 1
            if len(lines) > limit:
                hidden = len(lines) - limit + 1
                lines = [*lines[:limit-1], f'{hidden} additional rows appear in the final summary']
            # Leave the last column unused to avoid terminal autowrap.
            lines = [line[:self.viewport.columns-1] for line in lines]
        if self.previous_lines:
            self.stream.write(f'\x1b[{self.previous_lines}A\x1b[J')
        self._write(lines)
        self.previous_lines = len(lines)

    def finish(self, *, interrupted=False):
        if self.mode == 'live':
            self._refresh('Interrupted' if interrupted else 'Suite finished')
        elif self.mode == 'log':
            if interrupted:
                for key in self.order[self.cursor:]:
                    # Keep the ordered final summaries unambiguous after interruption.
                    self._write(self._lines(key))
            self._write([self._summary() + ('; interrupted' if interrupted else '')])
