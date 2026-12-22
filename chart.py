import arabic_reshaper
import pandas as pd
from bidi.algorithm import get_display
from notify import frame_phrase, riyadh
from scan_result import Signal
from timeframes import CandleSet
_BEFORE = 5
_UP, _DOWN, _MARK = ('#26a69a', '#ef5350', '#ffd54a')
_FONT = 'DejaVu Sans'

def _shapes_arabic() -> bool:
    from matplotlib import ft2font
    return getattr(ft2font, '__libraqm_version__', None) is not None

def _arabic(text: str) -> str:
    return text if _shapes_arabic() else get_display(arabic_reshaper.reshape(text), base_dir='R')

def draw_chart(signal: Signal, candles: CandleSet, path) -> None:
    import matplotlib
    matplotlib.use('Agg')
    from matplotlib import pyplot as plt
    frame = getattr(candles, signal.frame)
    pattern = next((e.facts for e in signal.log if e.rule in ('dls', 'second_entry')))
    first = max(0, frame.index.get_loc(pattern.get('candle1', pattern.get('ec'))) - _BEFORE)
    view = frame.iloc[first:frame.index.searchsorted(pd.Timestamp(signal.time), side='right')]
    at = view.index.get_loc
    with plt.rc_context({'font.family': _FONT}):
        fig, ax = plt.subplots(figsize=(10, 7), dpi=130, facecolor='black')
        try:
            ax.set_facecolor('black')
            for x, row in enumerate(view.itertuples()):
                color = _UP if row.close >= row.open else _DOWN
                ax.vlines(x, row.low, row.high, color=color, linewidth=1.4)
                body = abs(row.close - row.open) or (view['high'].max() - view['low'].min()) / 400
                ax.add_patch(plt.Rectangle((x - 0.32, min(row.open, row.close)), 0.64, body, color=color))

            def mark(moment, label, above):
                x = at(moment)
                y = view['high' if above else 'low'].iloc[x]
                ax.annotate(label, (x, y), xytext=(0, 38 if above else -38), textcoords='offset points', ha='center', va='bottom' if above else 'top', color=_MARK, fontsize=17, fontweight='bold', arrowprops={'arrowstyle': '->', 'color': _MARK, 'linewidth': 2})
            if 'candle1' in pattern:
                mark(pattern['candle1'], '1', above=False)
                mark(pattern['candle2'], '2', above=True)
                for shift in pattern['shifts']:
                    mark(shift, _arabic('انتقال'), above=True)
                mark(pattern['candle3'], '3', above=False)
                ax.hlines(view['low'].iloc[at(pattern['candle1'])], at(pattern['candle1']), at(pattern['candle3']) + 1, color='#90caf9', linestyle='--', linewidth=1)
            else:
                mark(pattern['ec'], _arabic('ابتلاعية'), above=False)
            end = len(view) - 1
            right = end + max(3, len(view) * 0.15)
            for label, price, color in (('الدخول', signal.entry, 'white'), ('الوقف', signal.stop, _DOWN), ('الهدف', signal.target, _UP)):
                ax.hlines(price, end, right, color=color, linewidth=2)
                ax.text(right + 0.2, price, _arabic(f'{label} {price:.2f}'), color=color, va='center', fontsize=12)

            def tick(x):
                moment = riyadh(view.index[x])
                return f'{moment:%d/%m}\n{moment:%H:%M}'
            step = max(1, len(view) // 10)
            ticks = list(range(0, len(view), step))
            ax.set_xticks(ticks, [tick(x) for x in ticks])
            ax.set_xlim(-1, right + max(4, len(view) * 0.2))
            low, high = (min(view['low'].min(), signal.stop), max(view['high'].max(), signal.target))
            pad = (high - low) * 0.15
            ax.set_ylim(low - pad, high + pad)
            ax.tick_params(colors='white', labelsize=9)
            for spine in ax.spines.values():
                spine.set_color('#555')
            ax.grid(color='#222')
            ax.set_axisbelow(True)
            ax.set_title(_arabic(f'{signal.symbol} - {frame_phrase(signal.frame)} - توقيت السعودية'), color='white', fontsize=14)
            fig.tight_layout()
            fig.savefig(path, format='png', facecolor='black')
        finally:
            plt.close(fig)
