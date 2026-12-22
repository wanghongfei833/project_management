"""项目外包账务：外包项维护、转款发起、历史支出归集。"""
from __future__ import annotations

from ._common import *  # noqa: F401,F403
from ..services.payments import can_pay_for_project


def _get_project(project_id: int):
    project = db.session.get(Project, int(project_id))
    if project is None:
        flash("项目不存在", "warning")
        return None
    return project


def _require_outsourcing_access(project: Project) -> bool:
    if can_pay_for_project(int(project.id)):
        return True
    flash("只有项目负责人、管理员或财务可以查看和管理外包账务", "danger")
    return False


def _require_outsourcing_writable(project: Project) -> bool:
    if project.status != "closed":
        return True
    flash("项目已清算关闭，外包账务为只读状态", "warning")
    return False


def _load_item(project: Project, outsourcing_id: int):
    return ProjectOutsourcingItem.query.filter_by(
        id=int(outsourcing_id),
        project_id=int(project.id),
    ).first()


def _prepare_child_choices(
    form: ProjectOutsourcingForm,
    project: Project,
    *,
    current_child_id: int | None = None,
) -> None:
    children = linked_child_candidates_for_outsourcing(
        int(project.id),
        include_child_id=current_child_id,
    )
    form.linked_child_project_id.choices = [
        (0, "不关联子项目（手工填写外包合同金额）")
    ] + [(int(child.id), child.name) for child in children]


def _validate_outsourcing_form(
    form: ProjectOutsourcingForm,
    project: Project,
    *,
    item: ProjectOutsourcingItem | None = None,
) -> tuple[int, int | None, str | None]:
    linked_child_id = int(form.linked_child_project_id.data or 0)
    if linked_child_id:
        allowed_ids = {
            int(child.id)
            for child in linked_child_candidates_for_outsourcing(
                int(project.id),
                include_child_id=(
                    int(item.linked_child_project_id)
                    if item and item.linked_child_project_id
                    else None
                ),
            )
        }
        if linked_child_id not in allowed_ids:
            return 0, None, "所选子项目不是当前项目的有效关联子项目"
        duplicate = ProjectOutsourcingItem.query.filter(
            ProjectOutsourcingItem.project_id == int(project.id),
            ProjectOutsourcingItem.linked_child_project_id == linked_child_id,
            ProjectOutsourcingItem.status != "cancelled",
        )
        if item is not None:
            duplicate = duplicate.filter(
                ProjectOutsourcingItem.id != int(item.id)
            )
        if duplicate.first() is not None:
            return 0, None, "该子项目已经存在未取消的外包项"
        return 0, linked_child_id, None

    if form.contract_amount_yuan.data is None:
        return 0, None, "未关联子项目时必须填写外包合同金额"
    contract_cents = yuan_to_cents(form.contract_amount_yuan.data)
    if contract_cents <= 0:
        return 0, None, "外包合同金额必须大于 0"
    return int(contract_cents), None, None


def _apply_outsourcing_form(
    item: ProjectOutsourcingItem,
    form: ProjectOutsourcingForm,
    *,
    contract_cents: int,
    linked_child_id: int | None,
) -> None:
    item.title = form.title.data.strip()
    item.vendor_name = form.vendor_name.data.strip()
    item.child_collects = bool(linked_child_id and request.form.get("child_collects")=="1")
    item.linked_child_project_id = linked_child_id
    item.contract_amount_cents = int(contract_cents)
    item.status = form.status.data
    item.note = (form.note.data or "").strip() or None


@bp.get("/projects/<int:project_id>/outsourcing")
@login_required
def project_outsourcing_page(project_id: int):
    project = _get_project(project_id)
    if project is None:
        return redirect(url_for("main.dashboard"))
    if not _require_outsourcing_access(project):
        return redirect(url_for("main.project_detail", project_id=project.id))

    summary = project_outsourcing_summary(int(project.id))
    return render_template(
        "outsourcing_list.html",
        project=project,
        summary=summary,
        fund_account_label=fund_account_label,
        is_admin=is_admin(),
    )


@bp.route(
    "/projects/<int:project_id>/outsourcing/new",
    methods=["GET", "POST"],
)
@login_required
def project_outsourcing_new(project_id: int):
    project = _get_project(project_id)
    if project is None:
        return redirect(url_for("main.dashboard"))
    if not _require_outsourcing_access(project):
        return redirect(url_for("main.project_detail", project_id=project.id))
    if not _require_outsourcing_writable(project):
        return redirect(
            url_for("main.project_outsourcing_page", project_id=project.id)
        )

    form = ProjectOutsourcingForm()
    _prepare_child_choices(form, project)
    if request.method == "GET":
        form.linked_child_project_id.data = 0
        form.status.data = "active"

    if form.validate_on_submit():
        contract_cents, linked_child_id, error = _validate_outsourcing_form(
            form, project
        )
        if error:
            flash(error, "danger")
        else:
            item = ProjectOutsourcingItem(
                project_id=int(project.id),
                company_id=(
                    int(project.company_id)
                    if project.company_id
                    else active_company_id()
                ),
                created_by_user_id=int(current_user.id),
            )
            _apply_outsourcing_form(
                item,
                form,
                contract_cents=contract_cents,
                linked_child_id=linked_child_id,
            )
            db.session.add(item)
            db.session.flush()
            _log_project_activity(
                int(project.id),
                "outsourcing.create",
                f"新增外包项「{item.title}」，外包方：{item.vendor_name}"
                + (
                    "，合同金额动态读取关联子项目"
                    if linked_child_id
                    else f"，合同金额 ¥{format_cents(contract_cents)}"
                ),
                detail=f"outsourcing_id={item.id}",
            )
            db.session.commit()
            flash("外包项已创建", "success")
            return redirect(
                url_for(
                    "main.project_outsourcing_page",
                    project_id=project.id,
                    _anchor=f"outsourcing-{item.id}",
                )
            )

    return render_template(
        "outsourcing_form.html",
        project=project,
        form=form,
        item=None,
        is_admin=is_admin(),
    )


@bp.route(
    "/projects/<int:project_id>/outsourcing/<int:outsourcing_id>/edit",
    methods=["GET", "POST"],
)
@login_required
def project_outsourcing_edit(project_id: int, outsourcing_id: int):
    project = _get_project(project_id)
    if project is None:
        return redirect(url_for("main.dashboard"))
    if not _require_outsourcing_access(project):
        return redirect(url_for("main.project_detail", project_id=project.id))
    if not _require_outsourcing_writable(project):
        return redirect(
            url_for("main.project_outsourcing_page", project_id=project.id)
        )
    item = _load_item(project, outsourcing_id)
    if item is None:
        flash("外包项不存在", "warning")
        return redirect(
            url_for("main.project_outsourcing_page", project_id=project.id)
        )

    form = ProjectOutsourcingForm()
    _prepare_child_choices(
        form,
        project,
        current_child_id=item.linked_child_project_id,
    )
    if request.method == "GET":
        form.title.data = item.title
        form.vendor_name.data = item.vendor_name
        form.linked_child_project_id.data = int(
            item.linked_child_project_id or 0
        )
        if not item.linked_child_project_id:
            form.contract_amount_yuan.data = cents_to_yuan(
                int(item.contract_amount_cents or 0)
            )
        form.status.data = item.status
        form.note.data = item.note or ""

    if form.validate_on_submit():
        contract_cents, linked_child_id, error = _validate_outsourcing_form(
            form,
            project,
            item=item,
        )
        if error:
            flash(error, "danger")
        else:
            current_summary = summarize_outsourcing_item(item)
            payment_count = len(current_summary.payments)
            if form.status.data == "cancelled" and payment_count > 0:
                flash(
                    "该外包项已有转款或关联支出记录，不能直接取消；如不再继续，请标记为已完成或先解除关联",
                    "danger",
                )
            else:
                if linked_child_id:
                    child = db.session.get(Project, int(linked_child_id))
                    proposed_contract = (
                        base_project_receivable_cents(int(child.id))
                        if child
                        else 0
                    )
                else:
                    proposed_contract = int(contract_cents)
                if (
                    form.status.data == "completed"
                    and proposed_contract
                    > current_summary.transferred_cents
                ):
                    outstanding = (
                        proposed_contract
                        - current_summary.transferred_cents
                    )
                    flash(
                        f"还有外包款 ¥{format_cents(outstanding)} 尚未转出，不能标记为已完成",
                        "warning",
                    )
                else:
                    _apply_outsourcing_form(
                        item,
                        form,
                        contract_cents=contract_cents,
                        linked_child_id=linked_child_id,
                    )
                    _log_project_activity(
                        int(project.id),
                        "outsourcing.update",
                        f"更新外包项「{item.title}」：外包方 {item.vendor_name}，状态 {OUTSOURCING_STATUS_LABELS.get(item.status, item.status)}",
                        detail=f"outsourcing_id={item.id}",
                    )
                    db.session.commit()
                    flash("外包项已更新", "success")
                    return redirect(
                        url_for(
                            "main.project_outsourcing_page",
                            project_id=project.id,
                            _anchor=f"outsourcing-{item.id}",
                        )
                    )

    return render_template(
        "outsourcing_form.html",
        project=project,
        form=form,
        item=item,
        is_admin=is_admin(),
    )


@bp.get(
    "/projects/<int:project_id>/outsourcing/<int:outsourcing_id>/pay"
)
@login_required
def project_outsourcing_pay(project_id: int, outsourcing_id: int):
    project = _get_project(project_id)
    if project is None:
        return redirect(url_for("main.dashboard"))
    if not _require_outsourcing_access(project):
        return redirect(url_for("main.project_detail", project_id=project.id))
    if not _require_outsourcing_writable(project):
        return redirect(
            url_for("main.project_outsourcing_page", project_id=project.id)
        )
    item = _load_item(project, outsourcing_id)
    if item is None or item.status != "active":
        flash("只有进行中的外包项可以发起转款", "warning")
        return redirect(
            url_for("main.project_outsourcing_page", project_id=project.id)
        )
    return redirect(
        url_for(
            "main.transactions_new",
            project_id=project.id,
            outsourcing_id=item.id,
        )
    )


@bp.post(
    "/projects/<int:project_id>/outsourcing/<int:outsourcing_id>/link-expense"
)
@login_required
def project_outsourcing_link_expense(
    project_id: int, outsourcing_id: int
):
    project = _get_project(project_id)
    if project is None:
        return redirect(url_for("main.dashboard"))
    if not _require_outsourcing_access(project):
        return redirect(url_for("main.project_detail", project_id=project.id))
    if not _require_outsourcing_writable(project):
        return redirect(
            url_for("main.project_outsourcing_page", project_id=project.id)
        )
    item = _load_item(project, outsourcing_id)
    if item is None or item.status == "cancelled":
        flash("外包项不存在或已取消", "warning")
        return redirect(
            url_for("main.project_outsourcing_page", project_id=project.id)
        )

    transaction_id = request.form.get("transaction_id", type=int)
    tx = db.session.get(Transaction, int(transaction_id)) if transaction_id else None
    if (
        tx is None
        or int(tx.project_id or 0) != int(project.id)
        or tx.type != TransactionType.EXPENSE.value
        or tx.status != "active"
        or tx.is_void
    ):
        flash("请选择当前项目下已批准且未作废的支出流水", "warning")
        return redirect(
            url_for(
                "main.project_outsourcing_page",
                project_id=project.id,
                _anchor=f"outsourcing-{item.id}",
            )
        )

    existing = ProjectOutsourcingPayment.query.filter_by(
        transaction_id=int(tx.id)
    ).first()
    if existing is not None:
        if int(existing.outsourcing_id) == int(item.id):
            flash("该支出已经关联到当前外包项", "info")
        else:
            flash("该支出已经关联到其他外包项，不能重复归集", "warning")
        return redirect(
            url_for(
                "main.project_outsourcing_page",
                project_id=project.id,
                _anchor=f"outsourcing-{item.id}",
            )
        )

    payment = ProjectOutsourcingPayment(
        outsourcing_id=int(item.id),
        project_id=int(project.id),
        company_id=(
            int(project.company_id)
            if project.company_id
            else active_company_id()
        ),
        transaction_id=int(tx.id),
        linked_by_user_id=int(current_user.id),
    )
    db.session.add(payment)
    _log_project_activity(
        int(project.id),
        "outsourcing.expense_link",
        f"将支出 #{tx.id} ¥{format_cents(int(tx.amount_cents))} 关联到外包项「{item.title}」",
        detail=f"outsourcing_id={item.id};transaction_id={tx.id}",
    )
    db.session.commit()
    flash("已有支出已关联到外包项", "success")
    return redirect(
        url_for(
            "main.project_outsourcing_page",
            project_id=project.id,
            _anchor=f"outsourcing-{item.id}",
        )
    )


@bp.post(
    "/projects/<int:project_id>/outsourcing/<int:outsourcing_id>/payments/<int:payment_id>/unlink"
)
@login_required
def project_outsourcing_unlink_expense(
    project_id: int,
    outsourcing_id: int,
    payment_id: int,
):
    project = _get_project(project_id)
    if project is None:
        return redirect(url_for("main.dashboard"))
    if not _require_outsourcing_access(project):
        return redirect(url_for("main.project_detail", project_id=project.id))
    if not _require_outsourcing_writable(project):
        return redirect(
            url_for("main.project_outsourcing_page", project_id=project.id)
        )
    item = _load_item(project, outsourcing_id)
    payment = ProjectOutsourcingPayment.query.filter_by(
        id=int(payment_id),
        outsourcing_id=int(outsourcing_id),
        project_id=int(project.id),
    ).first()
    if item is None or payment is None:
        flash("外包转款关联不存在", "warning")
        return redirect(
            url_for("main.project_outsourcing_page", project_id=project.id)
        )

    transaction_id = int(payment.transaction_id)
    _log_project_activity(
        int(project.id),
        "outsourcing.expense_unlink",
        f"解除外包项「{item.title}」与支出 #{transaction_id} 的关联",
        detail=f"outsourcing_id={item.id};transaction_id={transaction_id}",
    )
    db.session.delete(payment)
    db.session.commit()
    flash("已解除关联；原支出流水仍保留", "success")
    return redirect(
        url_for(
            "main.project_outsourcing_page",
            project_id=project.id,
            _anchor=f"outsourcing-{item.id}",
        )
    )
