from io import BytesIO
import uuid
import warnings
from PIL import Image, ImageOps, UnidentifiedImageError
from django.core.files.base import ContentFile
from django import forms
from .models import Challenge, Question

class ChallengeForm(forms.ModelForm):
    class Meta:
        model = Challenge
        fields = ['title', 'description', 'cover_image', 'shop_name', 'owner_name', 'shop_details', 'start_date', 'end_date', 'answer_points', 'share_points', 'active']
        widgets = {'description': forms.Textarea(attrs={'rows': 3}), 'shop_details': forms.Textarea(attrs={'rows': 3}), 'start_date': forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}), 'end_date': forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}), 'cover_image': forms.ClearableFileInput(attrs={'accept': 'image/jpeg,image/png,image/webp'})}
        labels = {'cover_image': 'Relay cover image', 'description': 'Relay details'}
        help_texts = {'cover_image': 'JPEG, PNG or WebP. Maximum 5 MB and 16 megapixels.', 'start_date': 'Optional. The relay opens on this date in India time.', 'end_date': 'Optional. Players can play until the end of this date in India time.'}
    def clean_cover_image(self):
        return clean_relay_image(self.cleaned_data.get('cover_image'))
    def clean_active(self):
        active = self.cleaned_data['active']
        if active and (not self.instance.pk or self.instance.questions.filter(active=True).count() < 2):
            raise forms.ValidationError('Add at least two active questions before publishing.')
        return active

class QuestionForm(forms.ModelForm):
    class Meta:
        model = Question
        fields = ['text', 'image', 'image_alt', 'option_a', 'option_b', 'option_c', 'option_d', 'correct_answer', 'active']
        widgets = {'text': forms.Textarea(attrs={'rows': 3}), 'image': forms.ClearableFileInput(attrs={'accept': 'image/jpeg,image/png,image/webp'})}
        labels = {'image': 'Question image (optional)'}
        help_texts = {'image': 'JPEG, PNG or WebP. Maximum 5 MB and 16 megapixels.', 'image_alt': 'Describe the image for players using a screen reader.'}
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.locked = bool(self.instance.pk and self.instance.attempts.exists())
        if self.locked:
            for name, field in self.fields.items():
                if name != 'active': field.disabled = True
    def clean_image(self):
        return clean_relay_image(self.cleaned_data.get('image'))

    def clean(self):
        data = super().clean()
        values = [str(data.get('option_' + letter, '')).strip().casefold() for letter in 'abcd']
        if len(set(values)) != 4:
            raise forms.ValidationError('Provide four distinct answer options.')
        return data


def clean_relay_image(upload):
    if not upload:
        return upload
    if getattr(upload, '_committed', False):
        upload.close()
        return upload
    if upload.size > 5 * 1024 * 1024:
        raise forms.ValidationError('Choose an image no larger than 5 MB.')
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(upload) as image:
                if image.format not in {'JPEG', 'PNG', 'WEBP'} or image.width * image.height > 16_000_000:
                    raise forms.ValidationError('Use a JPEG, PNG or WebP image up to 16 megapixels.')
                image.load()
                image = ImageOps.exif_transpose(image)
                alpha = image.mode in {'RGBA', 'LA'} or 'transparency' in image.info
                image = image.convert('RGBA' if alpha else 'RGB')
                image.info.clear()
                content = BytesIO()
                image.save(content, 'PNG' if alpha else 'JPEG', **({} if alpha else {'quality': 90}))
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombWarning, Image.DecompressionBombError):
        raise forms.ValidationError('Choose a valid JPEG, PNG or WebP image.')
    if content.tell() > 5 * 1024 * 1024:
        raise forms.ValidationError('Use a smaller image, up to 5 MB.')
    return ContentFile(content.getvalue(), name=uuid.uuid4().hex + ('.png' if alpha else '.jpg'))
