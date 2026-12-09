"""Semantic palettes for the standalone canvas demo; no persisted settings."""
from types import MappingProxyType

_NAMES = ('deep','base','canvas','surface','elevated','text','secondary','muted',
          'ink','ink_secondary','ink_faint','accent','accent_soft','accent_deep',
          'selected','focus','border')
_ROWS = {
 'Charcoal Ivory': ('#0D0C0B','#12110F','#191715','#211E1B','#2A2622','#F4EEE3','#CBBFAF','#ADA397','#FFF8EA','#D9CCBB','#6F665D','#B7AD9E','#5A534C','#2E2A26','#3A3530','#F2E5D2','#746B62'),
 'Sepia Canvas': ('#15110E','#1C1713','#241E19','#2B241E','#342C25','#F3E8D8','#D3C1AA','#BAAA98','#FFF2DD','#D9B892','#7F6752','#C49C73','#7C5E42','#4D392C','#47382D','#F4DFC3','#856D58'),
 'Moss Canvas': ('#10110D','#151712','#1D2019','#242820','#2C3128','#EEE8DD','#C6C0B2','#B2B09E','#F7F1E3','#D2C8B4','#6C6B5F','#A5B08A','#596047','#353A2D','#394032','#ECE2CB','#777D6A'),
 'Dusty Blue Canvas': ('#101215','#15191D','#1C2228','#242B31','#2C343C','#ECE8E0','#C7C1B8','#B5B2AC','#F5F0E8','#D0C9BD','#6A7076','#A0B0C4','#55606F','#323A44','#36404B','#EEE3D2','#7A8592'),
 'Terracotta Canvas': ('#14100E','#1A1512','#231C18','#2B221D','#342923','#F2E8DB','#D1C0AF','#BAAA9B','#FFF3E3','#DFC8B1','#786558','#C99783','#774E40','#4A3129','#47352E','#F2DFCB','#8A7061'),
}

def _palette(row):
    values=dict(zip(_NAMES,row))
    values.update(playing=values['ink'], selected_border=values['accent'],
                  button_surface=values['surface'], button_active=values['accent_deep'])
    return MappingProxyType(values)

PALETTES = MappingProxyType({name:_palette(row) for name,row in _ROWS.items()})
DEFAULT_PALETTE = 'Charcoal Ivory'
# All imported references retain the same mapping; updated on the GUI thread only.
COLORS = dict(PALETTES[DEFAULT_PALETTE])
_active = DEFAULT_PALETTE

def palette_name():
    return _active

def set_palette(name):
    global _active
    values=PALETTES[name]
    COLORS.clear(); COLORS.update(values); _active=name

def stylesheet():
    from pathlib import Path
    text=(Path(__file__).parent/'theme.qss').read_text()
    for token,value in COLORS.items():
        text=text.replace('@'+token+';', value+';')
    return text


def structural_stylesheet():
    """Fixed geometry/style rules; recoloring never repolishes the virtual list."""
    import re
    from pathlib import Path
    text=(Path(__file__).parent/'theme.qss').read_text()
    text=re.sub(r'(?:[\w-]*color|background):\s*@\w+;', '', text)
    return re.sub(r'@\w+', 'transparent', text)

def control_stylesheet(selector):
    import re
    return '\n'.join(match.group(0) for match in re.finditer(r'[^{}]+\{[^{}]*\}',stylesheet())
                     if match.group(0).lstrip().startswith(selector))
