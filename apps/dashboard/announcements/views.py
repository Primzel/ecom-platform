"""Announcement bar dashboard page and its JSON endpoints. Staff only."""
from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views import View

from apps.dashboard.ajax import JsonApiView, StaffRequiredMixin
from apps.dashboard.announcements import services
from apps.dashboard.announcements.models import AnnouncementBar, AnnouncementMessage

TEMPLATE = 'announcements/dashboard/announcement_bar.html'


def page_strings():
    return {
        'saved': _('Announcement bar saved'),
        'reviewed': _('Messages marked as checked'),
        'fixErrors': _('Please fix the highlighted fields.'),
        'forbidden': _('You are not allowed to change the announcement bar.'),
        'failed': _('Something went wrong. Please try again.'),
        'loadFailed': _("Couldn't load the announcement bar. Reload the page to try again."),
        'leave': _('You have unsaved changes.'),
        'limitReached': _('You can have up to %(count)s messages.'),
        'confirmDelete': _('Delete this message?'),
        'newMessage': _('New message'),
        'noMessages': _('No messages yet. Add one to show it in the top bar.'),
        'previewEmpty': _('No messages are live right now, so the top bar shows only the phone number and links.'),
        'previewOff': _('Messages are switched off.'),
        'moveUp': _('Move up'),
        'moveDown': _('Move down'),
        'delete': _('Delete'),
        'edit': _('Edit link and schedule'),
        'linkBroken': _('The link target is missing or not public: the message is shown without a link.'),
        'status': {
            AnnouncementMessage.STATUS_LIVE: _('Live'),
            AnnouncementMessage.STATUS_HIDDEN: _('Hidden'),
            AnnouncementMessage.STATUS_SCHEDULED: _('Scheduled'),
            AnnouncementMessage.STATUS_ENDED: _('Ended'),
            'unsaved': _('Unsaved'),
        },
    }


class AnnouncementBarView(JsonApiView):
    """GET: the page. POST (JSON): save the bar and its messages; creates the bar when `version` is null."""
    http_method_names = ['get', 'post']

    def get(self, request):
        return render(request, TEMPLATE, {
            'styles': AnnouncementBar.STYLE_CHOICES,
            'link_types': AnnouncementMessage.LINK_TYPE_CHOICES,
            'target_types': [choice for choice in AnnouncementMessage.LINK_TYPE_CHOICES
                             if choice[0] != AnnouncementMessage.LINK_URL],
            'strings': page_strings(),
            'time_zone': settings.TIME_ZONE,
        })

    def handle(self, request, data):
        bar = services.save_bar(data, request.user)
        return services.serialize(bar, timezone.now())


class AnnouncementDataView(StaffRequiredMixin, View):
    http_method_names = ['get']

    def get(self, request):
        return JsonResponse(services.serialize(AnnouncementBar.current(), timezone.now()))
