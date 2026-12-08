package landenlabs.editmotion;

import android.app.Activity;
import android.graphics.Color;
import android.graphics.drawable.Animatable;
import android.graphics.drawable.Drawable;
import android.os.Bundle;
import android.util.TypedValue;
import android.view.Gravity;
import android.widget.GridLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.SeekBar;
import android.widget.TextView;

import java.lang.reflect.Field;
import java.util.ArrayList;
import java.util.List;

/**
 * Shows every animated-vector drawable named "wxa_*" (synced from ../wx-icons)
 * in a grid and animates them. Tap an icon to start/stop it.
 */
public class MainActivity extends Activity {

    private static final String ICON_PREFIX = "wxa_";
    private static final int MIN_SIZE_DP = 48;

    private GridLayout grid;
    private final List<ImageView> iconViews = new ArrayList<>();
    private int iconSizeDp;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);
        grid = findViewById(R.id.grid);

        SeekBar sizeBar = findViewById(R.id.size_bar);
        iconSizeDp = MIN_SIZE_DP + sizeBar.getProgress();
        sizeBar.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override
            public void onProgressChanged(SeekBar bar, int progress, boolean fromUser) {
                iconSizeDp = MIN_SIZE_DP + progress;
                applySize();
            }
            @Override public void onStartTrackingTouch(SeekBar bar) { }
            @Override public void onStopTrackingTouch(SeekBar bar) { }
        });

        findViewById(R.id.play_all).setOnClickListener(v -> setAllRunning(true));
        findViewById(R.id.stop_all).setOnClickListener(v -> setAllRunning(false));

        for (Field field : R.drawable.class.getFields()) {
            if (field.getName().startsWith(ICON_PREFIX)) {
                try {
                    addIcon(field.getName(), field.getInt(null));
                } catch (IllegalAccessException ignore) {
                }
            }
        }
        applySize();
    }

    @Override
    protected void onStart() {
        super.onStart();
        setAllRunning(true);
    }

    @Override
    protected void onStop() {
        setAllRunning(false);
        super.onStop();
    }

    private void addIcon(String name, int resId) {
        LinearLayout cell = new LinearLayout(this);
        cell.setOrientation(LinearLayout.VERTICAL);
        cell.setGravity(Gravity.CENTER_HORIZONTAL);
        cell.setBackgroundColor(0xff2a3644);
        int pad = dp(8);
        cell.setPadding(pad, pad, pad, pad);

        ImageView image = new ImageView(this);
        Drawable drawable = getDrawable(resId);
        image.setImageDrawable(drawable == null ? null : drawable.mutate());
        image.setScaleType(ImageView.ScaleType.FIT_CENTER);
        cell.addView(image);

        TextView label = new TextView(this);
        label.setText(name);
        label.setTextColor(Color.WHITE);
        label.setGravity(Gravity.CENTER);
        label.setPadding(0, dp(4), 0, 0);
        cell.addView(label);

        cell.setOnClickListener(v -> setRunning(image, !isRunning(image)));

        iconViews.add(image);
        grid.addView(cell);
    }

    private void applySize() {
        int sizePx = dp(iconSizeDp);
        for (ImageView image : iconViews) {
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(sizePx, sizePx);
            image.setLayoutParams(lp);
        }
        int cellPx = sizePx + dp(16 + 8);   // padding + default grid margins
        int widthPx = getResources().getDisplayMetrics().widthPixels - dp(16);
        grid.setColumnCount(Math.max(1, widthPx / cellPx));
    }

    private void setAllRunning(boolean run) {
        for (ImageView image : iconViews) {
            setRunning(image, run);
        }
    }

    private static boolean isRunning(ImageView image) {
        Drawable d = image.getDrawable();
        return d instanceof Animatable && ((Animatable) d).isRunning();
    }

    private static void setRunning(ImageView image, boolean run) {
        Drawable d = image.getDrawable();
        if (d instanceof Animatable) {
            Animatable anim = (Animatable) d;
            if (run && !anim.isRunning()) {
                anim.start();
            } else if (!run && anim.isRunning()) {
                anim.stop();
            }
        }
        image.setAlpha(run ? 1f : 0.6f);
    }

    private int dp(int value) {
        return Math.round(TypedValue.applyDimension(
                TypedValue.COMPLEX_UNIT_DIP, value, getResources().getDisplayMetrics()));
    }
}
