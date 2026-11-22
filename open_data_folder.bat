@echo off
if defined ORDER_RECON_DATA_DIR (
    explorer.exe "%ORDER_RECON_DATA_DIR%"
) else (
    explorer.exe "%LOCALAPPDATA%\OrderDataRecon\data"
)
