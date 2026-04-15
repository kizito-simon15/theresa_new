# apps/result/views_cards.py

from __future__ import annotations

import io
from datetime import datetime
from typing import Any, Dict, Iterable, List

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.db.models import Count, Q
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    JsonResponse,
)
from django.shortcuts import get_object_or_404, redirect
from django.template.loader import render_to_string
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.text import slugify
from django.views import View
from django.views.generic import (
    ListView,
    CreateView,
    UpdateView,
    DetailView,
    DeleteView,
    FormView,
    TemplateView,
)

from .forms_cards import (
    ResultCardTemplateForm,
    ResultCardBatchForm,
    ResultCardGenerateForm,
    StudentInfoFormSet,
    SchoolTermDatesForm,
)
from .models_calendar import SchoolTermDates
from .models_cards import (
    ResultCardTemplate,
    ResultCardBatch,
    ResultCard,
)
from .models_studentinfo import StudentInfos, StudentInfoStatus

# Third-party PDF engine (you must install it)
try:  # pragma: no cover - import guard
    from weasyprint import HTML, CSS
except Exception:  # pragma: no cover - any failure means PDFs not available
    HTML = None
    CSS = None


# ─────────────────────────────────────────────────────────────
# Small mixin: support ?next=/url/
# ─────────────────────────────────────────────────────────────
class SuccessUrlFromNextMixin:
    """
    If there is ?next=/some/url on GET/POST, use that as success_url.
    """

    def get_success_url(self):
        request = getattr(self, "request", None)
        if request and request.GET.get("next"):
            return request.GET["next"]
        if request and request.POST.get("next"):
            return request.POST["next"]
        return super().get_success_url()


# ─────────────────────────────────────────────────────────────
# Dashboard (home for Result Cards)
# ─────────────────────────────────────────────────────────────
class ResultCardsDashboardView(LoginRequiredMixin, PermissionRequiredMixin, TemplateView):
    """
    Main hub for Result Cards: high-level stats and quick links.
    """

    template_name = "cards/dashboard.html"
    permission_required = "result.view_resultcard"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        templates_qs = ResultCardTemplate.objects.all()
        batches_qs = ResultCardBatch.objects.select_related(
            "session", "term", "student_class", "exam_type"
        )
        cards_qs = ResultCard.objects.select_related("batch", "student")

        # Template stats
        templates_total = templates_qs.count()
        templates_active = templates_qs.filter(is_active=True).count()
        templates_inactive = max(templates_total - templates_active, 0)

        # Batch stats
        batches_total = batches_qs.count()
        status_counts = list(
            batches_qs.values("status").annotate(count=Count("id")).order_by("-count")
        )

        # Card stats
        cards_total = cards_qs.count()
        cards_printed = cards_qs.filter(printed=True).count()
        cards_unprinted = cards_total - cards_printed
        cards_printed_pct = round(cards_printed * 100 / cards_total) if cards_total else 0

        stats = {
            "templates_total": templates_total,
            "templates_active": templates_active,
            "templates_inactive": templates_inactive,
            "batches_total": batches_total,
            "cards_total": cards_total,
            "cards_printed": cards_printed,
            "cards_unprinted": cards_unprinted,
            "cards_printed_pct": cards_printed_pct,
        }

        recent_batches = batches_qs.order_by("-created_at", "-id")[:5]
        recent_cards = cards_qs.order_by("-id")[:5]

        ctx["stats"] = stats
        ctx["status_counts"] = status_counts
        ctx["recent_batches"] = recent_batches
        ctx["recent_cards"] = recent_cards
        return ctx


# ─────────────────────────────────────────────────────────────
# Templates
# ─────────────────────────────────────────────────────────────
class ResultCardTemplateListView(LoginRequiredMixin, PermissionRequiredMixin, ListView):
    model = ResultCardTemplate
    template_name = "cards/template_list.html"
    context_object_name = "templates"
    permission_required = "result.view_resultcardtemplate"

    def get_queryset(self):
        qs = super().get_queryset().order_by("-is_active", "name")
        q = self.request.GET.get("q")
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(description__icontains=q))
        return qs


class ResultCardTemplateCreateView(
    LoginRequiredMixin,
    PermissionRequiredMixin,
    SuccessUrlFromNextMixin,
    CreateView,
):
    model = ResultCardTemplate
    form_class = ResultCardTemplateForm
    template_name = "cards/template_form.html"
    permission_required = "result.add_resultcardtemplate"

    def get_success_url(self):
        return reverse("result:card-template-list")


class ResultCardTemplateUpdateView(
    LoginRequiredMixin,
    PermissionRequiredMixin,
    SuccessUrlFromNextMixin,
    UpdateView,
):
    model = ResultCardTemplate
    form_class = ResultCardTemplateForm
    template_name = "cards/template_form.html"
    permission_required = "result.change_resultcardtemplate"

    def get_success_url(self):
        return reverse("result:card-template-list")


class ResultCardTemplateDeleteView(
    LoginRequiredMixin,
    PermissionRequiredMixin,
    DeleteView,
):
    model = ResultCardTemplate
    template_name = "cards/template_confirm_delete.html"
    success_url = reverse_lazy("result:card-template-list")
    permission_required = "result.delete_resultcardtemplate"

    def delete(self, request, *args, **kwargs):
        self.object = self.get_object()
        name = self.object.name
        resp = super().delete(request, *args, **kwargs)
        messages.success(request, f'Template "{name}" deleted.')
        return resp


class ToggleTemplateActiveView(LoginRequiredMixin, PermissionRequiredMixin, View):
    """
    Toggle is_active for a template (supports AJAX).
    """

    permission_required = "result.change_resultcardtemplate"

    def post(self, request: HttpRequest, pk: int, *args, **kwargs) -> HttpResponse:
        template = get_object_or_404(ResultCardTemplate, pk=pk)
        template.is_active = not template.is_active
        template.save(update_fields=["is_active"])
        messages.info(
            request,
            f'Template "{template.name}" is now '
            f'{"active" if template.is_active else "inactive"}.',
        )

        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse({"ok": True, "is_active": template.is_active})

        return redirect(
            request.META.get("HTTP_REFERER", reverse("result:card-template-list"))
        )


# ─────────────────────────────────────────────────────────────
# Batches
# ─────────────────────────────────────────────────────────────
class ResultCardBatchListView(LoginRequiredMixin, PermissionRequiredMixin, ListView):
    model = ResultCardBatch
    template_name = "cards/batch_list.html"
    context_object_name = "batches"
    permission_required = "result.view_resultcardbatch"

    def get_queryset(self):
        qs = (
            super()
            .get_queryset()
            .select_related("session", "term", "student_class", "exam_type", "template")
            .annotate(card_count=Count("cards"))
            .order_by("-created_at", "-id")
        )

        # simple filters
        session_id = self.request.GET.get("session")
        term_id = self.request.GET.get("term")
        class_id = self.request.GET.get("class")
        exam_type_id = self.request.GET.get("exam_type")
        status = self.request.GET.get("status")

        if session_id:
            qs = qs.filter(session_id=session_id)
        if term_id:
            qs = qs.filter(term_id=term_id)
        if class_id:
            qs = qs.filter(student_class_id=class_id)
        if exam_type_id:
            qs = qs.filter(exam_type_id=exam_type_id)
        if status:
            qs = qs.filter(status=status)

        q = self.request.GET.get("q")
        if q:
            qs = qs.filter(
                Q(title__icontains=q)
                | Q(template__name__icontains=q)
                | Q(student_class__name__icontains=q)
            )

        return qs


class ResultCardBatchCreateView(
    LoginRequiredMixin,
    PermissionRequiredMixin,
    SuccessUrlFromNextMixin,
    CreateView,
):
    model = ResultCardBatch
    form_class = ResultCardBatchForm
    template_name = "cards/batch_form.html"
    permission_required = "result.add_resultcardbatch"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs

    def form_valid(self, form):
        form.instance.created_by = self.request.user
        resp = super().form_valid(form)
        messages.success(self.request, "Result card batch created successfully.")
        return resp

    def get_success_url(self):
        return reverse("result:card-batch-detail", kwargs={"pk": self.object.pk})


class ResultCardBatchUpdateView(
    LoginRequiredMixin,
    PermissionRequiredMixin,
    SuccessUrlFromNextMixin,
    UpdateView,
):
    model = ResultCardBatch
    form_class = ResultCardBatchForm
    template_name = "cards/batch_form.html"
    permission_required = "result.change_resultcardbatch"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs

    def form_valid(self, form):
        resp = super().form_valid(form)
        messages.success(self.request, "Result card batch updated successfully.")
        return resp

    def get_success_url(self):
        return reverse("result:card-batch-detail", kwargs={"pk": self.object.pk})


class ResultCardBatchDetailView(LoginRequiredMixin, PermissionRequiredMixin, DetailView):
    model = ResultCardBatch
    template_name = "cards/batch_detail.html"
    context_object_name = "batch"
    permission_required = "result.view_resultcardbatch"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        batch: ResultCardBatch = self.object

        cards_qs = (
            ResultCard.objects.filter(batch=batch)
            .select_related("student", "batch")
            # IMPORTANT: only use real DB fields here (no student__full_name)
            .order_by(
                "student__firstname",
                "student__middle_name",
                "student__surname",
                "student__registration_number",
                "id",
            )
        )

        total = cards_qs.count()
        printed = cards_qs.filter(printed=True).count()

        ctx["cards"] = cards_qs
        ctx["stats"] = {
            "total_cards": total,
            "printed_cards": printed,
            "unprinted_cards": total - printed,
        }
        ctx["generate_url"] = reverse("result:card-batch-generate", kwargs={"pk": batch.pk})
        ctx["pdf_url"] = reverse("result:card-batch-pdf", kwargs={"pk": batch.pk})
        return ctx


class ResultCardBatchDeleteView(
    LoginRequiredMixin,
    PermissionRequiredMixin,
    DeleteView,
):
    model = ResultCardBatch
    template_name = "cards/batch_confirm_delete.html"
    success_url = reverse_lazy("result:card-batch-list")
    permission_required = "result.delete_resultcardbatch"

    def delete(self, request, *args, **kwargs):
        self.object = self.get_object()
        title = self.object.title or str(self.object)
        resp = super().delete(request, *args, **kwargs)
        messages.success(request, f'Batch "{title}" deleted.')
        return resp


# ─────────────────────────────────────────────────────────────
# Card generation for a batch (marks + StudentInfos skeleton)
# ─────────────────────────────────────────────────────────────
class ResultCardBatchGenerateView(
    LoginRequiredMixin,
    PermissionRequiredMixin,
    FormView,
):
    """
    Generate cards for a batch and make sure StudentInfos records exist.
    """

    template_name = "cards/batch_generate.html"
    form_class = ResultCardGenerateForm
    permission_required = "result.add_resultcard"

    def dispatch(self, request: HttpRequest, *args, **kwargs):
        self.batch = get_object_or_404(ResultCardBatch, pk=kwargs.get("pk"))
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["batch"] = self.batch
        return kwargs

    def get_context_data(self, **kwargs):
        """
        Adds progress counters for the template.
        """
        ctx = super().get_context_data(**kwargs)
        batch = self.batch

        # total students in this batch
        total_students = batch.students_qs().count()

        cards_qs = ResultCard.objects.filter(batch=batch)
        generated_students = cards_qs.count()
        remaining_students = max(total_students - generated_students, 0)

        ctx["batch"] = batch
        ctx["total_students"] = total_students
        ctx["generated_students"] = generated_students
        ctx["remaining_students"] = remaining_students
        return ctx

    def form_valid(self, form: ResultCardGenerateForm):
        """
        Actual generation logic, then redirect back to the batch detail page.
        """
        batch = self.batch
        students = form.get_target_students()
        include_existing = form.should_include_existing()
        include_printed = form.should_include_printed()
        overwrite = form.should_overwrite_snapshots()

        created = 0
        touched = 0

        with transaction.atomic():
            for student in students:
                qs = ResultCard.objects.filter(batch=batch, student=student)

                # Skip if a card already exists and user chose not to include existing
                if not include_existing and qs.exists():
                    continue

                if qs.exists():
                    card = qs.select_for_update().first()
                    # Optionally skip already-printed cards
                    if not include_printed and card.printed:
                        continue
                    touched += 1
                else:
                    card = ResultCard(batch=batch, student=student)
                    created += 1

                # SINGLE mode → attach aggregate + snapshot
                if batch.is_single:
                    agg = batch.aggregate_for(student)
                    card.aggregate = agg
                    if overwrite and agg:
                        card.ensure_snapshot_from_aggregate()

                # Ensure StudentInfos exists for this context
                StudentInfos.objects.get_or_create(
                    student=student,
                    session=batch.session,
                    term=batch.term,
                    exam=batch.exam_type,
                    defaults={
                        "date_of_closing": timezone.now().date(),
                        "date_of_opening": timezone.now().date(),
                    },
                )

                card.save()

        messages.success(
            self.request,
            f"Generated cards for batch '{batch}': {created} created, {touched} updated.",
        )
        # Explicit redirect instead of FormView.get_success_url()
        return redirect("result:card-batch-detail", pk=batch.pk)


# ─────────────────────────────────────────────────────────────
# Single card preview (HTML)
# ─────────────────────────────────────────────────────────────
class ResultCardDetailView(LoginRequiredMixin, PermissionRequiredMixin, DetailView):
    """
    Print-friendly HTML view for one student's card.
    """

    model = ResultCard
    template_name = "cards/card_detail.html"
    context_object_name = "card"
    permission_required = "result.view_resultcard"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        card: ResultCard = self.object
        batch: ResultCardBatch = card.batch

        # StudentInfos for this student/session/term/exam
        info, _ = StudentInfos.objects.get_or_create(
            student=card.student,
            session=batch.session,
            term=batch.term,
            exam=batch.exam_type,
        )

        # Term dates
        term_dates = (
            SchoolTermDates.objects.filter(
                session=batch.session,
                term=batch.term,
                active=True,
            )
            .order_by("-id")
            .first()
        )

        # Subject aggregates (single exam only)
        subject_rows: List[Any] = []
        if batch.is_single:
            agg = card.aggregate or batch.aggregate_for(card.student)
            if agg:
                subject_rows = list(batch.subject_aggregates_for(agg))

        # --- total scores for "Jumla ya alama" ---
        total_marks_sum = None
        overall_total_marks = None
        if subject_rows:
            totals = [
                getattr(row, "total", None)
                for row in subject_rows
                if getattr(row, "total", None) is not None
            ]
            if totals:
                total_marks_sum = sum(totals)
                # each subject is /50
                overall_total_marks = len(totals) * 50

        ctx["batch"] = batch
        ctx["student"] = card.student
        ctx["student_info"] = info
        ctx["term_dates"] = term_dates
        ctx["subject_rows"] = subject_rows
        ctx["total_marks_sum"] = total_marks_sum
        ctx["overall_total_marks"] = overall_total_marks
        return ctx


class ResultCardTogglePrintedView(LoginRequiredMixin, PermissionRequiredMixin, View):
    """
    Toggle printed / not printed for one card.
    """

    permission_required = "result.change_resultcard"

    def post(self, request: HttpRequest, pk: int, *args, **kwargs) -> HttpResponse:
        card = get_object_or_404(ResultCard, pk=pk)

        if card.printed:
            card.printed = False
            card.printed_at = None
            msg = "Card marked as NOT printed."
        else:
            card.printed = True
            card.printed_at = timezone.now()
            card.printed_by = request.user if request.user.is_authenticated else None
            msg = "Card marked as printed."

        card.save()
        messages.info(request, msg)

        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse(
                {
                    "ok": True,
                    "printed": card.printed,
                    "printed_at": card.printed_at.isoformat() if card.printed_at else None,
                }
            )

        return redirect(
            request.META.get(
                "HTTP_REFERER",
                reverse("result:card-batch-detail", kwargs={"pk": card.batch_id}),
            )
        )


# ─────────────────────────────────────────────────────────────
# PDF mixin + views (single + batch)
# ─────────────────────────────────────────────────────────────
class ResultCardPDFMixin:
    """
    Shared helpers for PDF rendering.

    Uses WeasyPrint; make sure HTML is fairly self-contained.
    """

    pdf_template_name = "cards/card_pdf_bundle.html"

    def _ensure_pdf_engine(self):
        if HTML is None:  # pragma: no cover
            raise ImproperlyConfigured(
                "WeasyPrint is required for PDF generation. "
                "Install it with: pip install weasyprint"
            )

    def _build_entries(
        self, batch: ResultCardBatch, cards: Iterable[ResultCard]
    ) -> Dict[str, Any]:
        """
        Build data for each card: student info, subjects, totals, etc.
        """
        cards = list(cards)
        if not cards:
            return {"entries": [], "term_dates": None}

        # Single term dates object for the whole batch
        term_dates = (
            SchoolTermDates.objects.filter(
                session=batch.session,
                term=batch.term,
                active=True,
            )
            .order_by("-id")
            .first()
        )

        entries: List[Dict[str, Any]] = []

        for card in cards:
            # StudentInfos for this student/session/term/exam
            info, _ = StudentInfos.objects.get_or_create(
                student=card.student,
                session=batch.session,
                term=batch.term,
                exam=batch.exam_type,
            )

            # Subject aggregates (single exam only)
            subject_rows: List[Any] = []
            if batch.is_single:
                agg = card.aggregate or batch.aggregate_for(card.student)
                if agg:
                    subject_rows = list(batch.subject_aggregates_for(agg))

            total_marks_sum = None
            overall_total_marks = None
            if subject_rows:
                totals = [
                    getattr(row, "total", None)
                    for row in subject_rows
                    if getattr(row, "total", None) is not None
                ]
                if totals:
                    total_marks_sum = sum(totals)
                    overall_total_marks = len(totals) * 50

            entries.append(
                {
                    "card": card,
                    "student": card.student,
                    "student_info": info,
                    "subject_rows": subject_rows,
                    "total_marks_sum": total_marks_sum,
                    "overall_total_marks": overall_total_marks,
                }
            )

        return {"entries": entries, "term_dates": term_dates}

    def _render_pdf_response(
        self,
        request: HttpRequest,
        batch: ResultCardBatch,
        cards: Iterable[ResultCard],
        filename_suffix: str = "",
    ) -> HttpResponse:
        """
        Render a PDF for the given cards and return as HttpResponse.
        """
        self._ensure_pdf_engine()

        data = self._build_entries(batch, cards)
        entries = data["entries"]
        if not entries:
            messages.warning(request, "There are no cards to generate a PDF for this batch.")
            return redirect("result:card-batch-detail", pk=batch.pk)

        context = {
            "batch": batch,
            "card_entries": entries,
            "term_dates": data["term_dates"],
            "generated_at": timezone.now(),
            "school_name": getattr(settings, "SCHOOL_NAME", ""),
        }

        html_string = render_to_string(self.pdf_template_name, context, request=request)
        html = HTML(string=html_string, base_url=request.build_absolute_uri("/"))
        pdf_bytes = html.write_pdf(stylesheets=[])

        # Build filename
        base_name = f"{batch.student_class} {batch.session} {batch.term} {batch.exam_type}"
        if filename_suffix:
            base_name = f"{base_name} {filename_suffix}"
        filename = slugify(base_name) or "result-cards"

        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{filename}.pdf"'
        return response


class ResultCardPDFView(
    LoginRequiredMixin,
    PermissionRequiredMixin,
    ResultCardPDFMixin,
    View,
):
    """
    Generate a PDF for a single card.
    """

    permission_required = "result.view_resultcard"

    def get(self, request: HttpRequest, pk: int, *args, **kwargs) -> HttpResponse:
        card = get_object_or_404(
            ResultCard.objects.select_related("batch", "student"),
            pk=pk,
        )
        batch = card.batch
        return self._render_pdf_response(
            request,
            batch,
            cards=[card],
            filename_suffix=f"student-{card.student_id}",
        )


class ResultCardBatchPDFView(
    LoginRequiredMixin,
    PermissionRequiredMixin,
    ResultCardPDFMixin,
    View,
):
    """
    Generate a PDF for many cards in the same batch.

    Usage:
      • /result/cards/batches/<pk>/pdf/           → all cards in batch
      • /result/cards/batches/<pk>/pdf/?cards=1,2 → only given card IDs

    You can easily hook this to checkboxes in the batch detail template.
    """

    permission_required = "result.view_resultcard"

    def get(self, request: HttpRequest, pk: int, *args, **kwargs) -> HttpResponse:
        batch = get_object_or_404(ResultCardBatch, pk=pk)

        # Parse selected card IDs (comma-separated or ?card=1&card=2)
        raw_ids = request.GET.get("cards", "")
        ids_from_param = []
        if raw_ids:
            for part in raw_ids.split(","):
                part = part.strip()
                if not part:
                    continue
                try:
                    ids_from_param.append(int(part))
                except ValueError:
                    continue
        ids_from_list = []
        for part in request.GET.getlist("card"):
            try:
                ids_from_list.append(int(part))
            except ValueError:
                continue

        selected_ids = set(ids_from_param + ids_from_list)

        qs = ResultCard.objects.filter(batch=batch).select_related("student", "batch")

        if selected_ids:
            qs = qs.filter(pk__in=selected_ids)

        # Optional: only include StudentInfos with status=APPROVED
        only_approved = request.GET.get("include_incomplete") not in ("1", "true", "yes", "on")
        if only_approved:
            approved_student_ids = StudentInfos.objects.filter(
                session=batch.session,
                term=batch.term,
                exam=batch.exam_type,
                status=StudentInfoStatus.APPROVED,
            ).values_list("student_id", flat=True)
            qs = qs.filter(student_id__in=approved_student_ids)

        cards = list(qs.order_by(
            "student__firstname",
            "student__middle_name",
            "student__surname",
            "student__registration_number",
            "id",
        ))

        return self._render_pdf_response(request, batch, cards, filename_suffix="batch")


# ─────────────────────────────────────────────────────────────
# Form status + editing StudentInfos for a batch
# ─────────────────────────────────────────────────────────────
class ResultCardBatchInfoStatusView(
    LoginRequiredMixin,
    PermissionRequiredMixin,
    TemplateView,
):
    """
    Shows completion status of StudentInfos for a batch and lets
    you edit behaviour/comments + term dates in one screen.
    """

    template_name = "cards/batch_form_status.html"
    permission_required = "result.change_resultcard"

    def dispatch(self, request: HttpRequest, *args, **kwargs):
        self.batch = get_object_or_404(ResultCardBatch, pk=kwargs.get("pk"))
        return super().dispatch(request, *args, **kwargs)

    # ---------- helpers to build formset + term dates form ----------

    def _get_infos_queryset(self):
        """
        Return StudentInfos queryset for all students in this batch.
        If some students don't have StudentInfos yet, create them on the fly.
        """
        # All students expected in this batch
        students = list(self.batch.students_qs())
        if not students:
            return StudentInfos.objects.none()

        # Existing StudentInfos for this batch context
        existing_qs = StudentInfos.objects.filter(
            student__in=students,
            session=self.batch.session,
            term=self.batch.term,
            exam=self.batch.exam_type,
        )

        existing_ids = set(existing_qs.values_list("student_id", flat=True))

        # Create missing rows (basic skeleton – dates use model defaults)
        missing_students = [s for s in students if s.id not in existing_ids]
        for s in missing_students:
            StudentInfos.objects.create(
                student=s,
                session=self.batch.session,
                term=self.batch.term,
                exam=self.batch.exam_type,
            )

        # Final queryset (including just-created ones)
        return (
            StudentInfos.objects.filter(
                student__in=students,
                session=self.batch.session,
                term=self.batch.term,
                exam=self.batch.exam_type,
            )
            .select_related("student")
            .order_by(
                "student__firstname",
                "student__middle_name",
                "student__surname",
                "student__registration_number",
                "id",
            )
        )

    def get_formset(self):
        qs = self._get_infos_queryset()
        if self.request.method == "POST":
            return StudentInfoFormSet(self.request.POST, queryset=qs)
        return StudentInfoFormSet(queryset=qs)

    def get_term_dates_form(self):
        term_dates = (
            SchoolTermDates.objects.filter(
                session=self.batch.session,
                term=self.batch.term,
                active=True,
            )
            .order_by("-id")
            .first()
        )
        if self.request.method == "POST":
            return SchoolTermDatesForm(self.request.POST, instance=term_dates)
        return SchoolTermDatesForm(instance=term_dates)

    # ----------------------- context + GET ----------------------------

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        formset = kwargs.get("formset") or self.get_formset()
        term_dates_form = kwargs.get("term_dates_form") or self.get_term_dates_form()

        infos_qs = formset.queryset
        total = infos_qs.count()
        complete = sum(1 for info in infos_qs if info.is_complete())
        incomplete = max(total - complete, 0)

        ctx.update(
            batch=self.batch,
            formset=formset,
            term_dates_form=term_dates_form,
            total_infos=total,
            complete_infos=complete,
            incomplete_infos=incomplete,
        )
        return ctx

    # ----------------------------- POST -------------------------------

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        """
        Save all StudentInfos (behaviour, comments, status) + term dates.
        We use set_status() so that status_updated_by / status_updated_at work.
        """
        formset = self.get_formset()
        term_dates_form = self.get_term_dates_form()

        if formset.is_valid() and term_dates_form.is_valid():
            with transaction.atomic():
                user = request.user if request.user.is_authenticated else None

                # Save StudentInfos one-by-one so we can drive status helper
                for form in formset.forms:
                    info: StudentInfos = form.save(commit=False)
                    new_status = form.cleaned_data.get("status", info.status)

                    # If status changed – call helper to set + stamp user
                    if new_status != info.status:
                        info.set_status(new_status, user=user, save=False)
                    else:
                        # Status unchanged, but other fields might have changed.
                        # Still record who updated it.
                        if user is not None and form.has_changed():
                            info.status_updated_by = user

                    info.save()

                # Term dates
                term_dates = term_dates_form.save(commit=False)
                term_dates.session = self.batch.session
                term_dates.term = self.batch.term
                term_dates.active = True
                term_dates.save()

            messages.success(
                request,
                "Student details, form status and term dates have been saved.",
            )
            return redirect("result:card-batch-form-status", pk=self.batch.pk)

        messages.error(request, "Please correct the errors highlighted below.")
        return self.render_to_response(
            self.get_context_data(formset=formset, term_dates_form=term_dates_form)
        )


class ResultCardBatchDeleteForWindowView(
    LoginRequiredMixin,
    PermissionRequiredMixin,
    View,
):
    """
    Delete all ResultCardBatch objects (and their cards) that are linked
    to a given ExamWindow.

    Use this when you want to remove result-card data for a window so that
    the ExamWindow itself can be deleted (because ResultCardBatch.window
    uses on_delete=PROTECT).
    """

    permission_required = "result.delete_resultcardbatch"

    def post(self, request: HttpRequest, window_id: int, *args, **kwargs) -> HttpResponse:
        # Local import to avoid any circular imports
        from .models import ExamWindow

        window = get_object_or_404(ExamWindow, pk=window_id)

        # Batches for this window + how many cards they hold (for a nice message)
        qs = (
            ResultCardBatch.objects
            .filter(window=window)
            .annotate(card_count=Count("cards"))
        )

        if not qs.exists():
            messages.info(
                request,
                f'No result card batches are linked to exam window "{window.name}".',
            )
            return redirect(
                request.META.get("HTTP_REFERER", reverse("result:card-batch-list"))
            )

        total_batches = qs.count()
        total_cards = sum(b.card_count for b in qs)

        # CASCADE from ResultCardBatch → ResultCard will handle deleting cards
        with transaction.atomic():
            qs.delete()

        messages.success(
            request,
            f'Deleted {total_batches} batch(es) '
            f'and {total_cards} card(s) for exam window "{window.name}".',
        )

        # honour ?next= if provided, then fall back to window detail, then batch list
        next_url = request.POST.get("next") or request.GET.get("next")
        if next_url:
            return redirect(next_url)

        return redirect(
            request.META.get(
                "HTTP_REFERER",
                reverse("result:window-detail", kwargs={"pk": window.id}),
            )
        )
