"""Authored synthetic posts for the fully offline demonstration. No scraped data."""
from datetime import date

DEMO_TODAY = date(2030, 1, 1)
SOURCE = "synthetic_mobility"
APPLICATION_URL = "https://apply.example.org/forms/synthetic-mobility"
ACCEPT_TEXT = '''Erasmus+ Youth Exchange «Synthetic Bridges»
Project: Synthetic Bridges
Venue: Warsaw, Poland
Dates: 10-17 July 2030
Deadline: 15 June 2030
For whom: Participants aged 18-25 from Ukraine.
Funding: Accommodation, food and travel are fully covered.
Programme: Teamwork and creative learning.
Apply using the application form.'''
REVISED_TEXT = ACCEPT_TEXT.replace('15 June 2030', '20 June 2030')
REJECT_TEXT = '''Erasmus+ Youth Exchange «Synthetic Online»
Venue: online
Dates: 10-17 July 2030
Deadline: 15 June 2030
Apply using the application form.'''


def channel_html(text=ACCEPT_TEXT, *, message_id=2, source=SOURCE):
    import html
    return f'''<html><body><div class="tgme_widget_message" data-post="{source}/{message_id}">
<div class="tgme_widget_message_text">{html.escape(text).replace(chr(10), '<br/>')}
<a href="{APPLICATION_URL}">Application</a></div>
<a href="https://t.me/{source}/{message_id}">source</a>
<time datetime="2030-01-01T10:00:00Z"></time></div></body></html>'''
