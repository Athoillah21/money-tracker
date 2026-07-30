@echo off
rem =====================================================================
rem  commit.bat -- stage everything, write a commit message describing
rem                what actually changed, and push to GitHub.
rem
rem  Usage
rem    commit.bat                      auto subject, commit, push
rem    commit.bat "Fix the range bar"  your subject, auto body, push
rem    commit.bat --no-push            commit only, push later yourself
rem    commit.bat "Fix it" --no-push
rem
rem  The message it builds looks like:
rem
rem    Update tracker: 5 files, +120 / -30
rem
rem    Added:
rem    api/index.py
rem    vercel.json
rem
rem    Modified:
rem    config/settings.py
rem
rem    Summary: 2 added, 1 modified, 0 deleted, 0 renamed
rem    Lines:   +120 / -30
rem
rem  Everything below is derived from `git diff --cached`, so the message
rem  cannot drift from the commit it is describing.
rem =====================================================================

setlocal enabledelayedexpansion

set "REMOTE_URL=https://github.com/Athoillah21/money-tracker.git"
set "DEFAULT_BRANCH=main"
set "MSG=%TEMP%\money-tracker-commit-msg.txt"

rem Run against the folder holding this script, not wherever it was called
rem from -- double-clicking it from Explorer starts in system32.
pushd "%~dp0"

set "SUBJECT="
set "PUSH=1"

:parse
if "%~1"=="" goto parsed
if /i "%~1"=="--no-push" goto parse_nopush
if /i "%~1"=="-n" goto parse_nopush
set "SUBJECT=%~1"
shift
goto parse
:parse_nopush
set "PUSH=0"
shift
goto parse
:parsed


rem ------------------------------------------------------- prerequisites

where git >nul 2>&1
if errorlevel 1 (
    echo [X] Git is not on PATH. Install it from https://git-scm.com/download/win
    goto fail
)

set "WHOAMI="
for /f "delims=" %%v in ('git config user.email 2^>nul') do set "WHOAMI=%%v"
if not defined WHOAMI (
    echo [X] Git does not know who you are yet. Run these once:
    echo.
    echo       git config --global user.name  "Your Name"
    echo       git config --global user.email "you@example.com"
    echo.
    goto fail
)


rem ---------------------------------------------------- repo and remote

if not exist ".git" (
    echo [*] No repository here yet -- creating one on branch %DEFAULT_BRANCH%.
    git init >nul || goto fail
    rem Set the branch name on the unborn HEAD; `git branch -M` needs a commit
    rem to rename on older Git versions.
    git symbolic-ref HEAD refs/heads/%DEFAULT_BRANCH% || goto fail
)

git remote get-url origin >nul 2>&1
if errorlevel 1 (
    echo [*] Adding remote origin -^> %REMOTE_URL%
    git remote add origin "%REMOTE_URL%" || goto fail
)


rem ----------------------------------------------------------- staging

git add -A || goto fail

rem A finance app going to a public repo. .gitignore already excludes these,
rem but a file added before the rule existed stays tracked, and `git add -A`
rem would happily keep committing it every time.
set "LEAKED="
echo.
for /f "delims=" %%f in ('git diff --cached --name-only') do call :check_secret "%%f"
if defined LEAKED (
    echo.
    echo [X] Refusing to commit: the file^(s^) listed above hold real data.
    echo.
    echo     They are in .gitignore, so anything staged was tracked before
    echo     the rule existed. Untrack it, keeping the file on disk:
    echo.
    echo       git rm --cached ^<filename^>
    echo.
    goto fail
)

git diff --cached --quiet
if not errorlevel 1 (
    echo [=] Nothing to commit -- the working tree is already clean.
    if "%PUSH%"=="1" goto push
    goto done
)


rem ------------------------------------------------- read what changed

call :count A ADDED
call :count M MODIFIED
call :count D DELETED
call :count R RENAMED
set /a TOTAL=ADDED+MODIFIED+DELETED+RENAMED

set /a INS=0
set /a DELS=0
for /f "tokens=1,2" %%a in ('git diff --cached --numstat') do (
    rem Binary files report "-" for both counts.
    if not "%%a"=="-" set /a INS+=%%a
    if not "%%b"=="-" set /a DELS+=%%b
)

rem The top-level folder every change sits under, if there is just one --
rem that is the scope worth naming in the subject line.
set "SCOPE="
set "SCOPE_MIXED=0"
for /f "delims=/ tokens=1" %%d in ('git diff --cached --name-only') do (
    if not defined SCOPE (
        set "SCOPE=%%d"
    ) else (
        if /i not "!SCOPE!"=="%%d" set "SCOPE_MIXED=1"
    )
)

if not defined SUBJECT call :make_subject


rem -------------------------------------------------- build the message

> "%MSG%" echo(!SUBJECT!
>>"%MSG%" echo(

call :section A "Added"
call :section M "Modified"
call :section D "Deleted"
call :section R "Renamed"

>>"%MSG%" echo(Summary: %ADDED% added, %MODIFIED% modified, %DELETED% deleted, %RENAMED% renamed
>>"%MSG%" echo(Lines:   +%INS% / -%DELS%


rem ------------------------------------------------------------ commit

echo.
echo ---------------------------------------------------------------
type "%MSG%"
echo ---------------------------------------------------------------
echo.

git commit -F "%MSG%" >nul
if errorlevel 1 (
    echo [X] The commit failed. Git's output is above.
    goto fail
)
del "%MSG%" >nul 2>&1

for /f "delims=" %%h in ('git log -1 --format^=%%h') do set "SHA=%%h"
echo [OK] Committed !SHA! -- %TOTAL% file^(s^), +%INS% / -%DELS%

if "%PUSH%"=="0" (
    echo [=] Not pushing ^(--no-push^). Send it up later with:  git push
    goto done
)


rem -------------------------------------------------------------- push

:push
set "BRANCH=%DEFAULT_BRANCH%"
for /f "delims=" %%b in ('git rev-parse --abbrev-ref HEAD 2^>nul') do set "BRANCH=%%b"

echo [*] Pushing !BRANCH! to origin...
echo     ^(first push opens a GitHub sign-in window -- that is expected^)
git push -u origin !BRANCH!
if errorlevel 1 (
    echo.
    echo [X] Push failed. The usual causes:
    echo.
    echo     * The GitHub repo already has commits this one does not.
    echo       Join the histories, then run this script again:
    echo           git pull --rebase origin !BRANCH!
    echo.
    echo     * Sign-in was cancelled or the credentials are stale.
    echo       Clear them in: Control Panel ^> Credential Manager
    echo       ^> Windows Credentials ^> git:https://github.com
    echo.
    goto fail
)
echo [OK] Pushed to %REMOTE_URL%
goto done


rem ------------------------------------------------------- subroutines

:check_secret
rem  %1 = one staged path. Flags it if it holds real data.
rem
rem  Compared name by name rather than with `findstr /x`: git writes LF-only
rem  lines into the pipe and findstr's exact-match mode then matches nothing
rem  at all, which turns this guard into a no-op that looks like it passed.
rem  Exact names matter too -- a substring test for ".env" would also catch
rem  .env.example, which is meant to be committed.
set "P=%~1"
set "BAD="
if /i "%~x1"==".sqlite3"       set "BAD=1"
if /i "%~nx1"=="db.sqlite3.bak" set "BAD=1"
if /i "%~nx1"==".env"          set "BAD=1"
if /i "%~nx1"==".env.local"    set "BAD=1"
if /i "%~nx1"=="transfer.json" set "BAD=1"
if defined BAD (
    set "LEAKED=1"
    echo     !P!
)
exit /b 0

:count
rem  %1 = diff-filter letter, %2 = variable to set
for /f %%n in ('git diff --cached --name-only --diff-filter=%~1 ^| find /c /v ""') do set "%~2=%%n"
exit /b 0

:section
rem  %1 = diff-filter letter, %2 = heading. Git writes the paths straight
rem  into the file rather than going through `echo`, so a filename with an
rem  ampersand or a bracket in it cannot break the message.
set "N=0"
for /f %%n in ('git diff --cached --name-only --diff-filter=%~1 ^| find /c /v ""') do set "N=%%n"
if "%N%"=="0" exit /b 0
>>"%MSG%" echo(%~2:
git diff --cached --name-only --diff-filter=%~1 >>"%MSG%"
>>"%MSG%" echo(
exit /b 0

:make_subject
rem One file: name it. Several: name the folder they share, if they share one.
if %TOTAL%==1 (
    for /f "delims=" %%f in ('git diff --cached --name-only') do set "ONE=%%f"
    if %ADDED%==1     set "SUBJECT=Add !ONE!"
    if %DELETED%==1   set "SUBJECT=Remove !ONE!"
    if not defined SUBJECT set "SUBJECT=Update !ONE!"
    exit /b 0
)
set "VERB=Update"
if %ADDED%==%TOTAL%   set "VERB=Add"
if %DELETED%==%TOTAL% set "VERB=Remove"
if "%SCOPE_MIXED%"=="0" (
    set "SUBJECT=%VERB% !SCOPE!: %TOTAL% files, +%INS% / -%DELS%"
) else (
    set "SUBJECT=%VERB% %TOTAL% files across the project, +%INS% / -%DELS%"
)
exit /b 0


rem ------------------------------------------------------------- exits

:fail
popd
call :hold
endlocal
exit /b 1

:done
echo.
popd
call :hold
endlocal
exit /b 0

:hold
rem Keep the window open when the script was double-clicked in Explorer,
rem where there is no console left to read the output in.
echo %cmdcmdline% | find /i "%~nx0" >nul
if not errorlevel 1 pause
exit /b 0
