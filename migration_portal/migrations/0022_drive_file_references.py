from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("migration_portal", "0021_projectshare_per_user"),
    ]

    operations = [
        migrations.AddField(
            model_name="document",
            name="drive_file_id",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="correspondence",
            name="drive_file_id",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="handoveract",
            name="drive_file_id",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
    ]
