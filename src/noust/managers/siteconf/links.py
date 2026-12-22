# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Say in a site that a link under an application's directory is followed only to what its owner owns.

The web server reads the tree an application's account writes. nginx is told
``disable_symlinks if_not_owner from=<the application's directory>`` beside every ``root`` and
``alias`` inside it, and Apache ``SymLinksIfOwnerMatch`` in a ``<Directory>`` of that directory and
of every one below it that a site names: from there down, a link (``current``, a release's
``public``, a link the application made at run time) is followed only when the link and what it
names have one owner.

The templates write it for a new site (``app_tree`` in their context). :func:`bind_links` writes it
into a site that is already on disk, changing only those lines: the pass that brings the sites an
earlier version wrote up to date, and a site translated to the other web server, use it. Pure: text
in, text out.
"""

from __future__ import annotations

import re

from noust.managers.siteconf.tree import Arg, Block, Directive, Kind, Tree, Word, parse

__all__ = ["bind_links", "is_bound", "served_directories", "unbind_links", "usable_tree"]

#: A directory the rule can name without quoting: what nginx and Apache read as one word.
_PLAIN_PATH = re.compile(r"/[A-Za-z0-9._/@+=,~-]*")

#: The nginx directive and the Apache option the rule is made of.
_NGINX_RULE = "disable_symlinks"
_APACHE_OPTION = "SymLinksIfOwnerMatch"
_FOLLOW_ALL = "FollowSymLinks"


def usable_tree(app_tree: str) -> str | None:
    """
    Say how a site names an application's directory, or that it cannot.

    Args:
        app_tree: The directory, as the store records it.

    Returns:
        The directory without a trailing slash; None when it is not an absolute path of plain
        characters (a site would have to quote it, and Noust writes none such).
    """
    tree = app_tree.rstrip("/")
    if not tree or not _PLAIN_PATH.fullmatch(tree):
        return None
    return tree


def _inside(path: str, tree: str) -> bool:
    """
    Args:
        path: A directory a site names.
        tree: The application's directory.

    Returns:
        Whether the path is the directory or below it.
    """
    path = path.rstrip("/")
    return path == tree or path.startswith(tree + "/")


def _word(text: str) -> Word:
    """
    Args:
        text: A token that needs no quoting.

    Returns:
        It as the tree holds a token.
    """
    return Word(raw=text, value=text, line=0, column=0)


def _indent(prefix: str) -> str:
    """
    Args:
        prefix: The whitespace before a statement.

    Returns:
        The indentation of its line.
    """
    return prefix.rsplit("\n", 1)[-1]


def bind_links(text: str, kind: Kind, app_tree: str) -> str:
    """
    Write the rule into a site, for every directory it serves inside an application's tree.

    nginx: beside each ``root`` and ``alias`` inside the tree, ``disable_symlinks if_not_owner
    from=<tree>;`` (one in the block that holds it; one already there is set to this). Apache: in
    each ``<Directory>`` inside the tree, ``FollowSymLinks`` becomes ``SymLinksIfOwnerMatch``, and a
    ``<Directory <tree>>`` with ``Options +SymLinksIfOwnerMatch`` goes right before the first of
    them, so the links above the served directory are checked too. Nothing else changes.

    Args:
        text: The site.
        kind: Its dialect.
        app_tree: The application's directory.

    Returns:
        The site with the rule; the same text when it already says it, or when the directory is
        not one a site can name.

    Raises:
        ParseError: The site does not parse.
    """
    tree_path = usable_tree(app_tree)
    if tree_path is None:
        return text
    tree = parse(text, kind)
    if kind == "nginx":
        _bind_nginx(tree, tree_path)
    else:
        _bind_apache(tree, tree_path)
    return tree.render()


def is_bound(text: str, kind: Kind, app_tree: str) -> bool:
    """
    Tell whether a site already says the rule for every directory it serves in the tree.

    Args:
        text: The site.
        kind: Its dialect.
        app_tree: The application's directory.

    Returns:
        True when :func:`bind_links` would change nothing.

    Raises:
        ParseError: The site does not parse.
    """
    return bind_links(text, kind, app_tree) == text


def served_directories(text: str, kind: Kind, app_tree: str) -> list[str]:
    """
    List the directories of an application's tree a site answers from.

    Args:
        text: The site.
        kind: Its dialect.
        app_tree: The application's directory.

    Returns:
        What each ``root`` and ``alias`` (nginx), or ``DocumentRoot`` and ``Alias`` (Apache), names
        inside the tree, once each, in order.

    Raises:
        ParseError: The site does not parse.
    """
    names = ("root", "alias") if kind == "nginx" else ("DocumentRoot", "Alias")
    found: list[str] = []

    def walk(container: Tree | Block) -> None:
        for node in container.children:
            if isinstance(node, Block):
                if node.raw_body is None:
                    walk(node)
            elif isinstance(node, Directive) and node.name.value in names and node.args:
                path = node.args[-1].word.value.rstrip("/")
                if _inside(path, app_tree.rstrip("/")) and path not in found:
                    found.append(path)

    walk(parse(text, kind))
    return found


def unbind_links(text: str, kind: Kind, app_tree: str) -> str:
    """
    Check links from the served directory down again, as a version before 4.4 can serve.

    A version before 4.4 makes ``current`` and the links of a release root's: from the
    application's directory they would be refused, and every site with them. nginx: a
    ``disable_symlinks`` that names the tree names ``$document_root`` again. Apache: the
    ``<Directory <tree>>`` :func:`bind_links` wrote goes, when it says nothing else. What is checked
    below the served directory stays.

    Args:
        text: The site.
        kind: Its dialect.
        app_tree: The application's directory.

    Returns:
        The site without the rule above the served directory; the same text when it has none.

    Raises:
        ParseError: The site does not parse.
    """
    tree_path = usable_tree(app_tree)
    if tree_path is None:
        return text
    tree = parse(text, kind)
    if kind == "nginx":
        _unbind_nginx(tree, tree_path)
    else:
        _unbind_apache(tree, tree_path)
    return tree.render()


def _unbind_nginx(container: Tree | Block, tree: str) -> None:
    """
    Make every ``disable_symlinks`` that checks from the tree check from the served directory.

    Args:
        container: The tree or a block of it.
        tree: The application's directory.
    """
    for node in container.children:
        if isinstance(node, Block) and node.raw_body is None:
            _unbind_nginx(node, tree)
        elif (
            isinstance(node, Directive)
            and node.name.value == _NGINX_RULE
            and [arg.word.value for arg in node.args] == ["if_not_owner", f"from={tree}"]
        ):
            node.args[1].word = _word("from=$document_root")


def _unbind_apache(container: Tree | Block, tree: str) -> None:
    """
    Take out the ``<Directory <tree>>`` that only says ``Options +SymLinksIfOwnerMatch``.

    Args:
        container: The tree or a block of it.
        tree: The application's directory.
    """
    for node in list(container.children):
        if not isinstance(node, Block):
            continue
        said = [
            (child.name.value, [arg.word.value for arg in child.args])
            for child in node.children
            if isinstance(child, Directive)
        ]
        if (
            _is_directory(node)
            and node.args[0].word.value.rstrip("/") == tree
            and len(node.children) == 1
            and said == [("Options", ["+" + _APACHE_OPTION])]
        ):
            at = container.children.index(node)
            if at + 1 < len(container.children):
                # The next element takes the place, blank line included, that this one had.
                container.children[at + 1].prefix = node.prefix
            container.children.remove(node)
        elif node.raw_body is None:
            _unbind_apache(node, tree)


def _bind_nginx(container: Tree | Block, tree: str) -> None:
    """
    Write ``disable_symlinks`` beside every root and alias in the tree, in place.

    Args:
        container: The tree or a block of it.
        tree: The application's directory.
    """
    wanted = [_word("if_not_owner"), _word(f"from={tree}")]
    index = 0
    while index < len(container.children):
        node = container.children[index]
        index += 1
        if isinstance(node, Block):
            if node.raw_body is None:
                _bind_nginx(node, tree)
            continue
        if not isinstance(node, Directive) or node.name.value not in ("root", "alias"):
            continue
        if len(node.args) != 1 or not _inside(node.args[0].word.value, tree):
            continue
        rule = next(
            (
                child
                for child in container.children
                if isinstance(child, Directive) and child.name.value == _NGINX_RULE
            ),
            None,
        )
        if rule is not None:
            if [arg.word.value for arg in rule.args] != [word.value for word in wanted]:
                rule.args = [Arg(" ", word) for word in wanted]
            continue
        container.children.insert(
            index,
            Directive(
                prefix="\n" + _indent(node.prefix),
                name=_word(_NGINX_RULE),
                args=[Arg(" ", word) for word in wanted],
                tail="",
                terminator=";",
                end_line=node.end_line,
            ),
        )
        index += 1


def _is_directory(node: object) -> bool:
    """
    Args:
        node: A node of an Apache tree.

    Returns:
        Whether it is a ``<Directory>`` block with one argument.
    """
    return isinstance(node, Block) and node.name.value == "Directory" and len(node.args) == 1


def _bind_apache(container: Tree | Block, tree: str) -> None:
    """
    Write ``SymLinksIfOwnerMatch`` for every ``<Directory>`` in the tree, in place.

    Args:
        container: The tree or a block of it.
        tree: The application's directory.
    """
    inside: list[Block] = []
    for node in container.children:
        if not isinstance(node, Block):
            continue
        if _is_directory(node) and _inside(node.args[0].word.value, tree):
            inside.append(node)
        elif node.raw_body is None:
            _bind_apache(node, tree)
    for directory in inside:
        _own_links_only(directory)
    if not inside or any(directory.args[0].word.value.rstrip("/") == tree for directory in inside):
        return
    first = inside[0]
    indent = _indent(first.prefix)
    # The new block takes the place of the first one, blank line included, and that one follows it.
    prefix, first.prefix = first.prefix, "\n" + indent
    container.children.insert(
        container.children.index(first),
        Block(
            prefix=prefix,
            name=_word("Directory"),
            args=[Arg(" ", _word(tree))],
            tail="",
            opener=">",
            children=[
                Directive(
                    prefix="\n" + indent + "    ",
                    name=_word("Options"),
                    args=[Arg(" ", _word("+" + _APACHE_OPTION))],
                    tail="",
                    terminator="",
                    end_line=first.line,
                )
            ],
            trailing="\n" + indent,
            closer="</Directory>",
            end_line=first.line,
            lead="<",
        ),
    )


def _own_links_only(directory: Block) -> None:
    """
    Make a ``<Directory>`` follow a link only to what the link's owner owns, in place.

    ``FollowSymLinks`` becomes ``SymLinksIfOwnerMatch`` with the same sign; a block with no
    ``Options`` gets ``Options +SymLinksIfOwnerMatch``.

    Args:
        directory: The block.
    """
    options = [
        child
        for child in directory.children
        if isinstance(child, Directive) and child.name.value == "Options"
    ]
    for option in options:
        for arg in option.args:
            value = arg.word.value
            if value.lstrip("+") == _FOLLOW_ALL:
                arg.word = _word(value.replace(_FOLLOW_ALL, _APACHE_OPTION))
    if options:
        return
    indent = _indent(directory.trailing) + "    "
    directory.children.insert(
        0,
        Directive(
            prefix="\n" + indent,
            name=_word("Options"),
            args=[Arg(" ", _word("+" + _APACHE_OPTION))],
            tail="",
            terminator="",
            end_line=directory.line,
        ),
    )
