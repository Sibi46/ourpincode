from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('relay_quiz', '0003_challenge_presentation_schedule')]
    operations = [migrations.AddField(model_name='run', name='invited_at', field=models.DateTimeField(blank=True, null=True))]
