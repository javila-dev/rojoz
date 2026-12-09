from decimal import Decimal

from django.contrib import messages
from django.db import transaction
from django.db.models import Count, Prefetch, Q
from django.shortcuts import render, redirect, get_object_or_404

from core.listing import hide_inactive, paginate, search

from . import finishes
from .forms import ProjectSettingsForm, HouseTypeForm, FinishCategoryForm, FinishOptionForm
from .models import Project, HouseType, FinishCategory, FinishOption, HouseTypeCategory, HouseTypeFinish


def _listing_context(request, queryset, search_fields, *, per_page=25, extra_active=False):
    """Aplica ``q`` + paginación y devuelve el contexto común de los listados."""
    query = (request.GET.get("q") or "").strip()
    page_obj = paginate(request, search(queryset, query, search_fields), per_page=per_page)
    return {
        "page_obj": page_obj,
        "query": query,
        "filters_active": bool(query) or extra_active,
    }


def project_list(request):
    projects = Project.objects.all().order_by("name")
    listing = _listing_context(request, projects, ["name", "city"], per_page=24)
    return render(
        request,
        "inventory/project_list.html",
        {"projects": listing["page_obj"].object_list, **listing},
    )


def project_settings(request, project_id):
    project = get_object_or_404(Project, pk=project_id)
    if request.method == "POST":
        form = ProjectSettingsForm(request.POST, instance=project)
        if form.is_valid():
            form.save()
            return redirect("inventory:project_settings", project_id=project.id)
    else:
        form = ProjectSettingsForm(instance=project)
    return render(request, "inventory/project_settings.html", {"project": project, "form": form})


def house_type_list(request, project_id):
    project = get_object_or_404(Project, pk=project_id)
    house_types = project.house_types.annotate(finish_count=Count("finish_offers")).order_by("name")

    if request.method == "POST":
        form = HouseTypeForm(request.POST, project=project)
        if form.is_valid():
            house_type = form.save(commit=False)
            house_type.project = project
            house_type.save()
            messages.success(request, "Tipo de casa creado. Ahora configura sus acabados.")
            return redirect("inventory:house_type_finishes", project_id=project.id, pk=house_type.id)
    else:
        form = HouseTypeForm(project=project)

    listing = _listing_context(request, house_types, ["name", "description"])
    return render(
        request,
        "inventory/house_type_list.html",
        {
            "project": project,
            "house_types": listing["page_obj"].object_list,
            "form": form,
            **listing,
        },
    )


def house_type_edit(request, project_id, pk):
    project = get_object_or_404(Project, pk=project_id)
    house_type = get_object_or_404(HouseType, pk=pk, project=project)

    if request.method == "POST":
        form = HouseTypeForm(request.POST, instance=house_type, project=project)
        if form.is_valid():
            form.save()
            return redirect("inventory:house_type_list", project_id=project.id)
    else:
        form = HouseTypeForm(instance=house_type, project=project)

    return render(
        request,
        "inventory/house_type_form.html",
        {"project": project, "form": form, "house_type": house_type},
    )


def _parse_price(raw):
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    return Decimal(digits) if digits else None


def house_type_finishes(request, project_id, pk):
    """Pestaña Acabados de un tipo de casa: qué ofrece, a qué precio y qué es obligatorio."""
    project = get_object_or_404(Project, pk=project_id)
    house_type = get_object_or_404(HouseType, pk=pk, project=project)
    other_house_types = project.house_types.exclude(pk=house_type.pk).order_by("name")

    if request.method == "POST":
        action = request.POST.get("action", "save")
        if action == "copy":
            source = other_house_types.filter(pk=request.POST.get("source") or 0).first()
            if source is None:
                messages.error(request, "Elige de qué tipo de casa copiar los acabados.")
            else:
                finishes.copy_finishes(source, house_type)
                messages.success(
                    request,
                    f"Acabados copiados de {source.name}. Ajusta solo lo que cambie y guarda.",
                )
        elif action == "offer_all":
            finishes.offer_full_catalog(house_type)
            messages.success(request, "Ahora esta casa ofrece todo el catálogo con los precios por defecto.")
        else:
            _save_house_type_finishes(request, project, house_type)
            messages.success(request, "Acabados guardados.")
        return redirect("inventory:house_type_finishes", project_id=project.id, pk=house_type.pk)

    modes = house_type.category_modes()
    offers = {offer.option_id: offer for offer in house_type.finish_offers.all()}
    categories = list(
        project.finish_categories.filter(is_active=True)
        .prefetch_related(Prefetch("options", queryset=FinishOption.objects.filter(is_active=True).order_by("name")))
        .order_by("order", "name")
    )
    rows = []
    for category in categories:
        options = []
        for option in category.options.all():
            offer = offers.get(option.id)
            options.append({
                "option": option,
                "offered": offer is not None,
                "price": offer.price if offer else None,
            })
        rows.append({
            "category": category,
            "mode": modes.get(category.id, HouseTypeCategory.Mode.OPTIONAL),
            "options": options,
        })

    return render(
        request,
        "inventory/house_type_finishes.html",
        {
            "project": project,
            "house_type": house_type,
            "other_house_types": other_house_types,
            "rows": rows,
            "modes": HouseTypeCategory.Mode.choices,
            "has_offers": bool(offers),
        },
    )


@transaction.atomic
def _save_house_type_finishes(request, project, house_type):
    post = request.POST
    valid_modes = set(HouseTypeCategory.Mode.values)
    categories = project.finish_categories.filter(is_active=True)
    for category in categories:
        mode = post.get(f"mode_{category.id}")
        if mode in valid_modes:
            HouseTypeCategory.objects.update_or_create(
                house_type=house_type, category=category, defaults={"mode": mode}
            )

    options = FinishOption.objects.filter(category__in=categories, is_active=True)
    offers = {offer.option_id: offer for offer in house_type.finish_offers.all()}
    for option in options:
        offered = post.get(f"offer_{option.id}") == "on"
        offer = offers.get(option.id)
        if not offered:
            if offer:
                offer.delete()
            continue
        price = _parse_price(post.get(f"price_{option.id}"))
        if price is not None and price == option.price:
            price = None  # Igual al catálogo: que siga al catálogo.
        if offer is None:
            HouseTypeFinish.objects.create(house_type=house_type, option=option, price=price)
        elif offer.price != price:
            offer.price = price
            offer.save(update_fields=["price"])


def house_type_delete(request, project_id, pk):
    project = get_object_or_404(Project, pk=project_id)
    house_type = get_object_or_404(HouseType, pk=pk, project=project)

    if request.method == "POST":
        house_type.delete()
        return redirect("inventory:house_type_list", project_id=project.id)

    return render(
        request,
        "inventory/confirm_delete.html",
        {
            "project": project,
            "object_name": house_type.name,
            "cancel_url": "inventory:house_type_list",
        },
    )


def finish_category_list(request, project_id):
    project = get_object_or_404(Project, pk=project_id)
    categories = project.finish_categories.all().order_by("order", "name")

    if request.method == "POST":
        form = FinishCategoryForm(request.POST)
        if form.is_valid():
            category = form.save(commit=False)
            category.project = project
            category.save()
            return redirect("inventory:finish_category_list", project_id=project.id)
    else:
        form = FinishCategoryForm()

    categories, inactive_ctx = hide_inactive(request, categories)
    listing = _listing_context(request, categories, ["name"])
    return render(
        request,
        "inventory/finish_category_list.html",
        {
            "project": project,
            "categories": listing["page_obj"].object_list,
            "form": form,
            **inactive_ctx,
            **listing,
        },
    )


def finish_category_edit(request, project_id, pk):
    project = get_object_or_404(Project, pk=project_id)
    category = get_object_or_404(FinishCategory, pk=pk, project=project)

    if request.method == "POST":
        form = FinishCategoryForm(request.POST, instance=category)
        if form.is_valid():
            form.save()
            return redirect("inventory:finish_category_list", project_id=project.id)
    else:
        form = FinishCategoryForm(instance=category)

    return render(
        request,
        "inventory/finish_category_form.html",
        {"project": project, "form": form, "category": category},
    )


def finish_category_delete(request, project_id, pk):
    project = get_object_or_404(Project, pk=project_id)
    category = get_object_or_404(FinishCategory, pk=pk, project=project)

    if request.method == "POST":
        category.delete()
        return redirect("inventory:finish_category_list", project_id=project.id)

    return render(
        request,
        "inventory/confirm_delete.html",
        {
            "project": project,
            "object_name": category.name,
            "cancel_url": "inventory:finish_category_list",
        },
    )


def finish_option_list(request, project_id):
    project = get_object_or_404(Project, pk=project_id)
    options = FinishOption.objects.filter(category__project=project).select_related("category").order_by("category__order", "name")

    if request.method == "POST":
        form = FinishOptionForm(request.POST, project=project)
        if form.is_valid():
            with transaction.atomic():
                form.save()
                form.save_offers()
            return redirect("inventory:finish_option_list", project_id=project.id)
    else:
        form = FinishOptionForm(project=project)

    # Una opción cuenta como inactiva si ella o su categoría están inactivas
    options, inactive_ctx = hide_inactive(
        request,
        options,
        Q(is_active=True) & (Q(category__isnull=True) | Q(category__is_active=True)),
    )
    categories = project.finish_categories.all().order_by("order", "name")
    if not inactive_ctx["show_inactive"]:
        categories = categories.filter(is_active=True)
    categories = list(categories)
    try:
        category_id = int(request.GET.get("categoria") or 0)
    except ValueError:
        category_id = 0
    category = next((c for c in categories if c.pk == category_id), None)
    if category:
        options = options.filter(category=category)
    listing = _listing_context(
        request, options, ["name", "unit", "category__name"], extra_active=bool(category)
    )
    return render(
        request,
        "inventory/finish_option_list.html",
        {
            "project": project,
            "options": listing["page_obj"].object_list,
            "form": form,
            "categories": categories,
            "category": category,
            **inactive_ctx,
            **listing,
        },
    )


def finish_option_edit(request, project_id, pk):
    project = get_object_or_404(Project, pk=project_id)
    option = get_object_or_404(FinishOption, pk=pk, category__project=project)

    if request.method == "POST":
        form = FinishOptionForm(request.POST, instance=option, project=project)
        if form.is_valid():
            with transaction.atomic():
                form.save()
                form.save_offers()
            return redirect("inventory:finish_option_list", project_id=project.id)
    else:
        form = FinishOptionForm(instance=option, project=project)

    return render(
        request,
        "inventory/finish_option_form.html",
        {"project": project, "form": form, "option": option},
    )


def finish_option_delete(request, project_id, pk):
    project = get_object_or_404(Project, pk=project_id)
    option = get_object_or_404(FinishOption, pk=pk, category__project=project)

    if request.method == "POST":
        option.delete()
        return redirect("inventory:finish_option_list", project_id=project.id)

    return render(
        request,
        "inventory/confirm_delete.html",
        {
            "project": project,
            "object_name": option.name,
            "cancel_url": "inventory:finish_option_list",
        },
    )
