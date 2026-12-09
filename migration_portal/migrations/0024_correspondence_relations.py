from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("migration_portal", "0023_correspondence_processing_queue")]
    operations = [
        migrations.AddField(
            model_name="correspondence", name="related_letter",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="related_replies", to="migration_portal.correspondence"),
        ),
        migrations.AddField(
            model_name="correspondence", name="relation_type",
            field=models.TextField(db_default="", default=""),
        ),
    ]
