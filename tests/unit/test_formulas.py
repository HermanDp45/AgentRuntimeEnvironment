from client.formulas import prepare, protect


def test_formulas_are_cut_out_before_markdown_and_code_is_left_alone():
    text = (
        "Цена $5, а не $10; код `echo $HOME $USER` и \\(x_1\\), затем $$y = 2$$.\n\n"
        "\\[\n\\Delta R_i\n\\]\n\n```sh\necho $a $b\n```"
    )
    source, found = protect(text)
    assert source == (
        "Цена $5, а не $10; код `echo $HOME $USER` и MATHIX0IX, затем MATHIX1IX.\n\n"
        "MATHIX2IX\n\n```sh\necho $a $b\n```"
    )
    assert [(item["display"], item["rows"]) for item in found] == [
        (False, ["x_1"]),
        (True, ["y = 2"]),
        (True, ["\\Delta R_i"]),
    ]


def test_prepare_translates_what_mathtext_lacks_and_refuses_the_rest():
    assert prepare("a \\le b \\Big( x \\Big) \\boxed{E = mc^{2}}", False) == [
        "a \\leq b ( x ) E = mc^{2}"
    ]
    # Модели вставляют узкие неразрывные пробелы, а пробел между цифрами — разряд числа.
    assert prepare("4\u202f300\\ \\text{млн\u202fкм}", True) == ["4\\,300\\ \\text{млн км}"]
    assert prepare("\\begin{aligned} a &= b \\\\ c &= d \\end{aligned}", True) == [
        "a = b",
        "c = d",
    ]
    assert prepare("A = \\begin{pmatrix} a \\end{pmatrix}", True) is None
