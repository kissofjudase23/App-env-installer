
""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""
" vim-plug
" https://github.com/junegunn/vim-plug
""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""

set nocompatible
" Before any other option or non-ASCII text (:help 'encoding'); nvim always uses utf-8
set encoding=utf-8
scriptencoding utf-8

" Before any <leader> mapping, including plugins' ('\' is also the default)
let mapleader = '\'

" Every autocmd joins this group so re-sourcing the vimrc does not duplicate them
augroup vimrc
    autocmd!
augroup END

" vim and nvim keep autoload in different dirs
let s:plug_path = has('nvim')
    \ ? stdpath('data') . '/site/autoload/plug.vim'
    \ : expand('~/.vim/autoload/plug.vim')
if empty(glob(s:plug_path))
    let s:curl = ['curl', '--retry', '3', '-fsSLo', s:plug_path, '--create-dirs',
        \ 'https://raw.githubusercontent.com/junegunn/vim-plug/master/plug.vim']
    " nvim runs a List without the shell, whose Windows flags Nvim 0.13 sets only after the vimrc
    let s:out = system(has('nvim') ? s:curl : join(map(copy(s:curl), 'shellescape(v:val)')))
    if v:shell_error || !filereadable(s:plug_path)
        " A broken-off download leaves part of the file, which would stop every later retry
        call delete(s:plug_path)
        echoerr 'vim-plug download failed: ' . trim(s:out)
    else
        " autoload dirs created after startup are not on the runtimepath yet
        execute 'source ' . fnameescape(s:plug_path)
        autocmd vimrc VimEnter * PlugInstall --sync | source $MYVIMRC
    endif
endif

if filereadable(s:plug_path)
    call plug#begin('~/.vim/plugged')
    " Both stay registered: vim and nvim share ~/.vim/plugged, so :PlugClean would delete the other's
    Plug 'tomasr/molokai', has('nvim') ? {'on': []} : {}
    Plug 'rebelot/kanagawa.nvim', has('nvim') ? {} : {'on': []}
    Plug 'preservim/nerdtree'
    Plug 'dense-analysis/ale'
    Plug 'junegunn/vim-easy-align'
    " The Vim side of fzf only; the fzf binary comes from the OS packages
    Plug 'junegunn/fzf'
    Plug 'junegunn/fzf.vim'
    Plug 'fatih/vim-go'
    call plug#end()
endif

" :PlugInstall / :PlugUpdate / :PlugClean / :PlugStatus

""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""
" nvim
""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""
if has('nvim')
    " ESC to leave terminal mode
    tnoremap <Esc> <C-\><C-n>

    execute 'nnoremap t<Enter> :bo vsp term://' . (has('win32') ? 'pwsh' : 'zsh') . '<CR>'

    " mouse in visual mode only, so the terminal's own selection keeps working
    set mouse=v
endif

""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""
" basic vim setting
" :help option-list
""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""
" plug#end() already enabled these; they remain for a first launch whose vim-plug download failed
filetype plugin indent on    " enable filetype-specific plugins
set number                   " enable line numbers
set autoindent               " enable autoindent
set expandtab                " use space instead of tab
set tabstop=4                " insert 4 spaces for a tab
set shiftwidth=4             " indent by 4 spaces

autocmd vimrc FileType yaml setlocal ts=2 sts=2 sw=2 expandtab

set listchars=tab:>-,trail:~
set list                     " show invisible characters
set autoread                 " auto read when file is changed from outside
set history=10000            " command-line history (nvim's default)
set cursorline               " highlight the cursor's line
set clipboard=unnamed,unnamedplus " access system clipboard (macOS, Linux)
set showmatch                " cursor shows matching ) and }
set showmode                 " show current mode
set backspace=indent,eol,start " backspace over everything in insert mode
set hlsearch                 " highlight search matches
set incsearch                " show matches while typing the pattern
set ignorecase smartcase     " case-insensitive search unless the pattern has capitals
set ruler                    " show the line and column number of the cursor position
set cc=120
set splitbelow
set splitright
" Windows tools still write CRLF files; show them without ^M, keep new files LF
let &fileformats = has('win32') ? 'unix,dos' : 'unix'

" Persistent undo; vim's default undodir is the file's own dir, nvim's is under stdpath('state')
if !has('nvim')
    set undodir=~/.vim/undo//
    if !isdirectory(expand('~/.vim/undo'))
        call mkdir(expand('~/.vim/undo'), 'p', 0700)
    endif
endif
set undofile

" Enable folding with indent
set foldmethod=indent
set foldlevel=99
set foldclose=all
" Enable folding with the spacebar
nnoremap <space> za

" Split navigation: <C-h/j/k/l> move to the split left/below/above/right
nnoremap <C-J> <C-W><C-J>
nnoremap <C-K> <C-W><C-K>
nnoremap <C-L> <C-W><C-L>
nnoremap <C-H> <C-W><C-H>

syntax on
" plugins are missing until the first PlugInstall finishes
silent! execute 'colorscheme' (has('nvim') ? 'kanagawa-wave' : 'molokai')

" F4 removes all trailing whitespace; F5 toggles NERDTree
nnoremap <F4> :let _s=@/<Bar>:%s/\s\+$//e<Bar>:let @/=_s<Bar><CR>


""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""
" vim-go
" https://github.com/fatih/vim-go
""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""
let g:go_fmt_command = "goimports"
let g:go_highlight_functions = 1
let g:go_highlight_methods = 1
let g:go_highlight_structs = 1
let g:go_highlight_operators = 1
let g:go_highlight_build_constraints = 1
let g:go_auto_type_info = 1
let g:go_highlight_array_whitespace_error = 1
let g:go_highlight_chan_whitespace_error = 1
let g:go_highlight_space_tab_error = 1
let g:go_highlight_trailing_whitespace_error = 1
let g:go_fmt_autosave = 1
let g:go_metalinter_autosave = 1
let g:go_list_type = "quickfix"
" golint is deprecated; gopls runs vet + staticcheck analyzers
let g:go_metalinter_command = 'gopls'
let g:go_gopls_staticcheck = 1

" nvim >= 0.11: native LSP replaces vim-go's and ALE's own gopls clients
if has('nvim-0.11')
    let g:go_gopls_enabled = 0
    let g:go_metalinter_autosave = 0
    " these vim-go features call gopls; native LSP provides K, <C-]>, omnifunc and gr* maps
    let g:go_auto_type_info = 0
    let g:go_def_mapping_enabled = 0
    let g:go_doc_keywordprg_enabled = 0
    let g:go_code_completion_enabled = 0
    let g:ale_disable_lsp = 1
    lua vim.lsp.config('gopls', { cmd = { 'gopls' }, filetypes = { 'go', 'gomod', 'gowork', 'gotmpl' }, root_markers = { 'go.work', 'go.mod', '.git' }, settings = { gopls = { staticcheck = true } } })
    lua vim.lsp.enable('gopls')
    autocmd vimrc LspAttach * nnoremap <buffer> <silent> gd <Cmd>lua vim.lsp.buf.definition()<CR>
endif

" gopls, goimports and dlv come from go_tools in config.yaml (or :GoInstallBinaries)


""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""
" fzf.vim (needs fzf >= 0.63)
" https://github.com/junegunn/fzf.vim
""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""
" :Files lists with $FZF_DEFAULT_COMMAND (fd, set by common.sh); previews use bat when installed
nnoremap <C-p> :Files<CR>
" :Rg searches file contents with ripgrep; type the pattern, then narrow the matches in fzf
nnoremap <C-f> :Rg<space>

" Also :Buffers, :History (recent files), :GFiles? (git status), :Lines, :Commands
" In the list: Ctrl-t / Ctrl-x / Ctrl-v open in a tab / split / vsplit; Tab marks several


""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""
" Easy Align setting
" https://github.com/junegunn/vim-easy-align
""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""
" Start interactive EasyAlign in visual mode (e.g. vipga)
xmap ga <Plug>(EasyAlign)

" Start interactive EasyAlign for a motion/text object (e.g. gaip)
nmap ga <Plug>(EasyAlign)

" vipga=
" visual-select inner paragraph
" Start EasyAlign command (ga)
" Align around =
"
" gaip=
" Start EasyAlign command (ga) for inner paragraph
" Align around =

""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""
" NERDTree setting
" use ':help NERD_tree.txt' to get more info
""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""
nnoremap <silent> <F5> :NERDTreeToggle<CR>
let g:NERDTreeDirArrowExpandable = '▸'
let g:NERDTreeDirArrowCollapsible = '▾'

let g:NERDTreeIgnore =
\[ '\.pyc$', '\.pyo$', '\.obj$', '\.o$', '\.so$', '\.egg$', '^\.git$',
\'.*\.so', '.*\.a']

let g:NERDTreeShowHidden=1

" Close Vim if NERDTree is the only window left
autocmd vimrc BufEnter * if (winnr("$") == 1
\&& exists("b:NERDTree") && b:NERDTree.isTabTree()) | q | endif

""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""
" ALE (Asynchronous Lint Engine)
" https://github.com/dense-analysis/ale
""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""
let g:ale_sign_warning = '--'
let g:ale_sign_error = '>>'
let g:ale_echo_msg_error_str = 'E'
let g:ale_echo_msg_warning_str = 'W'
let g:ale_echo_msg_format = '[%linter%] %s [%severity%]'

" [e / ]e jump between ALE problems; <C-h/j/k/l> stay on split navigation
nmap <silent> [e <Plug>(ale_previous_wrap)
nmap <silent> ]e <Plug>(ale_next_wrap)

""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""
" python.vim setting
""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""
" enable all Python syntax highlighting features
let g:python_highlight_all = 1
