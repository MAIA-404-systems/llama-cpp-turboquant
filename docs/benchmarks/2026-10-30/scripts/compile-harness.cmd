@echo off
call "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat" >nul
if errorlevel 1 exit /b 1
cl /nologo /O2 /EHsc /std:c++17 /MD /DLLAMA_SHARED /DGGML_SHARED /Iinclude /Iggml\include build-speed-oct29\penalties-harness.cpp /Fobuild-speed-oct29\penalties-harness.obj /Febuild-normal\bin\Release\penalties-harness.exe /link build-normal\src\Release\llama.lib build-normal\ggml\src\Release\ggml-base.lib
exit /b %errorlevel%
