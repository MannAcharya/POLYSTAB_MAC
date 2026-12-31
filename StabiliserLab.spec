# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['desktop.py'],
    pathex=[],
    binaries=[],
    datas=[('frontend/dist', 'dist'), ('stabiliser_training_data.csv', '.'), ('materials.csv', '.')],
    hiddenimports=['stabiliser_engine', 'sklearn.ensemble', 'sklearn.gaussian_process', 'sklearn.neighbors', 'sklearn.linear_model', 'sklearn.dummy', 'sklearn.pipeline', 'sklearn.preprocessing'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='StabiliserLab',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='StabiliserLab',
)
