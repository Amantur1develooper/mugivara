# -*- coding: utf-8 -*-
"""Заводит юридическое агентство Kunguroff & Partners.

Команда идемпотентная: ищет организацию по slug и обновляет, а не
плодит копии. Услуги добавляются только те, которых ещё нет, — правки
названий и цен, сделанные в админке, команда не затирает. Чтобы
перезаписать услуги целиком, есть --reset-services.

    python manage.py add_kunguroff
    python manage.py add_kunguroff --phone "0555 123456"
    python manage.py add_kunguroff --reset-services

ВАЖНО: тексты услуг ниже — черновик, написанный по типовому набору
юридических услуг, а не со слов самого агентства. Перед показом
клиентам их стоит согласовать: возможно, часть направлений они не
ведут, а что-то важное для них здесь не названо.
"""
from django.core.management.base import BaseCommand
from django.db import transaction

ORG = dict(
    slug="kunguroff-partners",
    name="Kunguroff & Partners",
    name_en="Kunguroff & Partners",
    description=(
        "Юридическое агентство: консультации, сопровождение бизнеса и "
        "представительство в судах. Ведём дела физических лиц и компаний — "
        "от разовой консультации до полного сопровождения спора.\n\n"
        "Стоимость считается по делу: она зависит от сложности, срочности и "
        "объёма работы, поэтому цену называем после первой беседы, когда "
        "понятна суть вопроса."
    ),
    description_en=(
        "Law firm: legal advice, business support and representation in court. "
        "We work with individuals and companies — from a single consultation "
        "to handling a dispute end to end.\n\n"
        "Fees depend on the complexity, urgency and scope of the matter, so we "
        "quote a price after the first conversation."
    ),
    instagram_url="https://www.instagram.com/kunguroffpartners1/",
    working_hours="Пн–Пт: 09:00–18:00",
)

# Цена 0 означает «договорная» — страница так её и показывает.
SERVICES = [
    (
        "Юридическая консультация",
        "Legal consultation",
        "Разберём ситуацию, скажем, есть ли перспектива, и предложим порядок "
        "действий. Если дело не стоит суда — скажем об этом прямо.",
        "We look at your situation, tell you whether it has merit and propose "
        "a plan of action.",
    ),
    (
        "Регистрация и ликвидация бизнеса",
        "Company registration and liquidation",
        "ОсОО, ИП, изменения в учредительных документах, смена директора и "
        "участников, закрытие компании.",
        "LLC and sole proprietor registration, changes to founding documents, "
        "change of director, closing a company.",
    ),
    (
        "Договоры: составление и проверка",
        "Contracts: drafting and review",
        "Составим договор под вашу сделку или проверим чужой — покажем, где в "
        "нём риск и что поправить до подписания.",
        "We draft a contract for your deal or review the other side's one and "
        "show where the risk is before you sign.",
    ),
    (
        "Представительство в суде",
        "Court representation",
        "Ведём дело в судах всех инстанций: готовим иск и доказательства, "
        "ходим на заседания, обжалуем решение.",
        "We handle cases at every court level: claim and evidence, hearings, "
        "appeals.",
    ),
    (
        "Взыскание долгов",
        "Debt recovery",
        "Претензия, иск, сопровождение исполнительного производства — до "
        "фактического возврата денег, а не до решения на бумаге.",
        "Demand letter, claim and enforcement — through to the money actually "
        "coming back, not just a judgment on paper.",
    ),
    (
        "Трудовые споры",
        "Employment disputes",
        "Незаконное увольнение, невыплата зарплаты, восстановление на работе. "
        "Работаем и со стороны сотрудника, и со стороны работодателя.",
        "Unlawful dismissal, unpaid wages, reinstatement. We act for employees "
        "and for employers.",
    ),
    (
        "Семейные дела",
        "Family law",
        "Развод, раздел имущества, алименты, определение места жительства "
        "ребёнка и порядка общения.",
        "Divorce, division of property, child support, custody and contact "
        "arrangements.",
    ),
    (
        "Недвижимость и земля",
        "Real estate and land",
        "Проверка объекта перед покупкой, оформление сделок, споры о границах "
        "и правах на участок, узаконение построек.",
        "Pre-purchase checks, conveyancing, boundary and title disputes, "
        "legalising buildings.",
    ),
    (
        "Наследство",
        "Inheritance",
        "Вступление в наследство, восстановление пропущенного срока, споры "
        "между наследниками.",
        "Accepting an inheritance, restoring a missed deadline, disputes "
        "between heirs.",
    ),
    (
        "Налоговые проверки и споры",
        "Tax audits and disputes",
        "Сопровождение проверки, возражения на акт, обжалование доначислений "
        "и штрафов.",
        "Support during an audit, objections to the report, appeals against "
        "additional charges and fines.",
    ),
    (
        "Абонентское обслуживание бизнеса",
        "Ongoing legal support for business",
        "Постоянный юрист для компании помесячно: договоры, кадровые "
        "документы, переписка с госорганами, срочные вопросы.",
        "A retained lawyer for your company on a monthly basis: contracts, HR "
        "paperwork, correspondence with authorities, urgent questions.",
    ),
]


class Command(BaseCommand):
    help = "Заводит юр. агентство Kunguroff & Partners с набором услуг"

    def add_arguments(self, parser):
        parser.add_argument("--phone", default="",
                            help="телефон / WhatsApp, например «0555 123456»")
        parser.add_argument("--address", default="",
                            help="адрес офиса")
        parser.add_argument("--reset-services", action="store_true",
                            help="удалить прежние услуги и записать заново")

    @transaction.atomic
    def handle(self, *args, **opts):
        from legal.models import LegalOrg, LegalService

        org, created = LegalOrg.objects.get_or_create(
            slug=ORG["slug"], defaults=dict(ORG, slug=ORG["slug"]))

        # Контакты дописываем, но не стираем: если телефон уже вбили в
        # админке, повторный запуск команды не должен его обнулить.
        changed = []
        if opts["phone"]:
            org.phone = opts["phone"]
            changed.append("phone")
        if opts["address"]:
            org.address = opts["address"]
            changed.append("address")
        if not org.instagram_url:
            org.instagram_url = ORG["instagram_url"]
            changed.append("instagram_url")
        if changed:
            org.save(update_fields=changed)

        self.stdout.write(
            self.style.SUCCESS(f"Организация {'создана' if created else 'найдена'}: "
                               f"{org.name} (id={org.id}, slug={org.slug})"))

        if opts["reset_services"]:
            n = LegalService.objects.filter(org=org).delete()[0]
            self.stdout.write(f"Удалено услуг: {n}")

        added = 0
        for i, (name, name_en, desc, desc_en) in enumerate(SERVICES, start=1):
            _, is_new = LegalService.objects.get_or_create(
                org=org, name=name,
                defaults=dict(
                    name_en=name_en,
                    description=desc,
                    description_en=desc_en,
                    price=0,              # 0 = «Договорная»
                    price_note="",
                    sort_order=i * 10,
                    is_active=True,
                ),
            )
            if is_new:
                added += 1
        self.stdout.write(self.style.SUCCESS(f"Услуг добавлено: {added} "
                                             f"(всего у организации: "
                                             f"{org.services.count()})"))

        if not org.phone:
            self.stdout.write(self.style.WARNING(
                "Телефон не задан — кнопки «Позвонить» и «Написать в WhatsApp» "
                "на странице не появятся, а заявка не сможет уйти. "
                "Задайте его: --phone \"0555 123456\" или в админке."))

        self.stdout.write(f"Страница: /ru/legal/{org.slug}/")
